import com.sun.jdi.*;
import com.sun.jdi.connect.AttachingConnector;
import com.sun.jdi.connect.Connector;
import com.sun.jdi.event.*;
import com.sun.jdi.request.*;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Java debugger backend for Terminal IDEA (JDI). Attaches to a JVM started with
 * -agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0
 * Requests:  id \t CMD \t args...   Responses: R \t id \t fields...  then  END \t id
 * Events:    E \t TYPE \t fields...
 */
public class IdeaDebugger {
    static PrintStream out;
    static VirtualMachine vm;
    static final Map<String, Bp> breakpoints = new ConcurrentHashMap<>();   // key file|pkg|line
    static final Map<Long, ObjectReference> objects = new ConcurrentHashMap<>();
    static boolean breakOnUncaught = true;
    static ExceptionRequest exceptionRequest;
    static final Object startLock = new Object();
    static boolean waiting, begun;          // the program waits at its start; the IDE has told it to begin
    static ThreadReference currentThread;
    static BreakpointRequest runToRequest;
    static MethodExitRequest karelRequest;
    static final Set<String> KAREL_COMMANDS = Set.of("moveForward", "turnLeft", "turnRight", "turnAround",
            "pickBeeper", "dropBeeper", "openWorld", "move", "putBeeper");
    // coverage mode: SUSPEND_NONE breakpoints on every line of the project's classes, removed after the first hit
    static volatile boolean coverage;
    static final Map<String, Set<Integer>> covLines = new ConcurrentHashMap<>();
    static final Map<String, Set<Integer>> covHits = new ConcurrentHashMap<>();
    static final List<String> covClasses = new ArrayList<>();
    static final Set<ReferenceType> instrumented = ConcurrentHashMap.newKeySet();
    static final String[] STEP_EXCLUDES = {"java.*", "javax.*", "sun.*", "jdk.*", "com.sun.*", "kotlin.*"};

    static final class Bp {
        String file, pkg, condition, log; int line;
        final List<BreakpointRequest> requests = new ArrayList<>();
        boolean verified;
        String key() { return file + "|" + pkg + "|" + line; }
    }

    public static void main(String[] args) throws Exception {
        out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, StandardCharsets.UTF_8);
        System.setOut(new PrintStream(OutputStream.nullOutputStream()));
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String line;
        while ((line = in.readLine()) != null) {
            String[] p = line.split("\t", -1);
            for (int i = 0; i < p.length; i++) p[i] = unesc(p[i]);
            String id = p[0];
            List<String[]> rows = new ArrayList<>();
            try {
                handle(p, rows);
            } catch (Throwable t) {
                rows.add(new String[]{"X", String.valueOf(t.getMessage() == null ? t.toString() : t.getMessage())});
            }
            synchronized (out) {
                for (String[] r : rows) {
                    String[] full = new String[r.length + 2];
                    full[0] = "R"; full[1] = id;
                    System.arraycopy(r, 0, full, 2, r.length);
                    write(full);
                }
                write(new String[]{"END", id});
                out.flush();
            }
            if (p.length > 1 && p[1].equals("QUIT")) return;
        }
    }

    // ------------------------------------------------------------------ protocol
    static String esc(String s) {
        if (s == null) return "";
        StringBuilder b = new StringBuilder();
        for (char c : s.toCharArray()) {
            if (c == '\\') b.append("\\\\");
            else if (c == '\t') b.append("\\t");
            else if (c == '\n') b.append("\\n");
            else if (c != '\r') b.append(c);
        }
        return b.toString();
    }

    static String unesc(String s) {
        if (s.indexOf('\\') < 0) return s;
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\' && i + 1 < s.length()) {
                char n = s.charAt(++i);
                b.append(n == 't' ? '\t' : n == 'n' ? '\n' : n);
            } else b.append(c);
        }
        return b.toString();
    }

    static void write(String[] fields) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < fields.length; i++) {
            if (i > 0) b.append('\t');
            b.append(esc(fields[i]));
        }
        out.println(b);
    }

    static void event(String... fields) {
        String[] full = new String[fields.length + 1];
        full[0] = "E";
        System.arraycopy(fields, 0, full, 1, fields.length);
        synchronized (out) {
            write(full);
            out.flush();
        }
    }

    // ------------------------------------------------------------------ commands
    static void handle(String[] p, List<String[]> rows) throws Exception {
        String cmd = p[1];
        switch (cmd) {
            case "ATTACH" -> attach(p[2], p[3]);
            case "BP" -> addBreakpoint(p[2], p[3], Integer.parseInt(p[4]), p.length > 5 ? p[5] : "", p.length > 6 ? p[6] : "");
            case "BPDEL" -> removeBreakpoint(p[2], p[3], Integer.parseInt(p[4]));
            case "EXCBP" -> { breakOnUncaught = p[2].equals("1"); updateExceptionRequest(); }
            case "RESUME" -> { if (p.length > 2 && p[2].equals("start")) begin(); else resume(); }
            case "STEP" -> step(Long.parseLong(p[2]), p[3]);
            case "PAUSE" -> { vm.suspend(); ThreadReference t = pickThread(); currentThread = t;
                              Location loc = t != null && t.frameCount() > 0 ? t.frame(0).location() : null;
                              suspended(t, "pause", loc, ""); }
            case "RUNTO" -> runTo(p[2], p[3], Integer.parseInt(p[4]));
            case "THREADS" -> {
                for (ThreadReference t : vm.allThreads()) {
                    if (t.threadGroup() != null && "system".equals(t.threadGroup().name())) continue;
                    rows.add(new String[]{"T", String.valueOf(t.uniqueID()), t.name(), status(t), t.isSuspended() ? "1" : "0"});
                }
            }
            case "FRAMES" -> {
                ThreadReference t = thread(p[2]);
                List<StackFrame> frames = t.frames();
                for (int i = 0; i < frames.size(); i++) {
                    Location l = frames.get(i).location();
                    String src = "";
                    try { src = l.sourcePath(); } catch (AbsentInformationException e) { /* no debug info */ }
                    rows.add(new String[]{"F", String.valueOf(i), l.declaringType().name(), l.method().name(), src,
                            String.valueOf(l.lineNumber())});
                }
            }
            case "VARS" -> {
                ThreadReference t = thread(p[2]);
                StackFrame f = t.frame(Integer.parseInt(p[3]));
                List<Value[]> pending = new ArrayList<>();
                ObjectReference self = f.thisObject();
                List<LocalVariable> locals;
                try { locals = f.visibleVariables(); } catch (AbsentInformationException e) { locals = List.of(); }
                Map<LocalVariable, Value> values = f.getValues(locals);
                List<String[]> collected = new ArrayList<>();
                if (self != null) collected.add(varRow("this", self.referenceType().name(), self, t));
                for (LocalVariable v : locals) collected.add(varRow(v.name(), v.typeName(), values.get(v), t));
                rows.addAll(collected);
            }
            case "CHILDREN" -> children(thread(p[2]), Long.parseLong(p[3]), rows);
            case "EVAL" -> {
                ThreadReference t = thread(p[2]);
                int frame = Integer.parseInt(p[3]);
                Value v = new Eval(t, frame, p[4]).evaluate();
                rows.add(varRow(p[4], v == null ? "null" : v.type().name(), v, t));
            }
            case "KARELTRACE" -> karelTrace(p[2].equals("1"));
            case "COVER" -> cover(p[2]);
            case "REDEFINE" -> rows.add(new String[]{"N", String.valueOf(redefine(p))});
            case "DETACH" -> { try { vm.dispose(); } catch (Exception e) { /* already gone */ } }
            case "EXCCLASS" -> exceptionClass(p[2]);
            case "FIELDWATCH" -> fieldWatch(p[2], p[3]);
            case "RESTART" -> restartFrame(thread(p[2]), Integer.parseInt(p[3]));
            case "SETVAR" -> setVariable(thread(p[2]), Integer.parseInt(p[3]), p[4], p[5]);
            case "STOP" -> { try { vm.exit(1); } catch (Exception e) { /* already gone */ } }
            case "QUIT" -> { try { vm.dispose(); } catch (Exception e) { /* ignore */ } }
            default -> rows.add(new String[]{"X", "unknown command " + cmd});
        }
    }

    static String status(ThreadReference t) {
        return switch (t.status()) {
            case ThreadReference.THREAD_STATUS_RUNNING -> "running";
            case ThreadReference.THREAD_STATUS_SLEEPING -> "sleeping";
            case ThreadReference.THREAD_STATUS_WAIT -> "waiting";
            case ThreadReference.THREAD_STATUS_MONITOR -> "blocked";
            case ThreadReference.THREAD_STATUS_ZOMBIE -> "finished";
            default -> "unknown";
        };
    }

    static ThreadReference thread(String id) {
        long tid = Long.parseLong(id);
        for (ThreadReference t : vm.allThreads()) if (t.uniqueID() == tid) return t;
        throw new IllegalArgumentException("no such thread " + id);
    }

    static ThreadReference pickThread() {
        for (ThreadReference t : vm.allThreads()) if (t.name().equals("main")) return t;
        List<ThreadReference> all = vm.allThreads();
        return all.isEmpty() ? null : all.get(0);
    }

    static void attach(String host, String port) throws Exception {
        AttachingConnector c = null;
        for (AttachingConnector a : Bootstrap.virtualMachineManager().attachingConnectors())
            if (a.transport().name().equals("dt_socket")) c = a;
        if (c == null) throw new IllegalStateException("socket attaching connector not found");
        Map<String, Connector.Argument> a = c.defaultArguments();
        a.get("hostname").setValue(host);
        a.get("port").setValue(port);
        if (a.containsKey("timeout")) a.get("timeout").setValue("10000");
        vm = c.attach(a);
        updateExceptionRequest();
        Thread loop = new Thread(IdeaDebugger::eventLoop, "event-loop");
        loop.setDaemon(true);
        loop.start();
    }

    static void updateExceptionRequest() {
        if (vm == null) return;
        EventRequestManager m = vm.eventRequestManager();
        if (exceptionRequest != null) { m.deleteEventRequest(exceptionRequest); exceptionRequest = null; }
        if (breakOnUncaught) {
            exceptionRequest = m.createExceptionRequest(null, false, true);
            exceptionRequest.setSuspendPolicy(EventRequest.SUSPEND_ALL);
            exceptionRequest.enable();
        }
    }

    // ------------------------------------------------------------------ exception classes, field watches, set value
    static final Set<String> excClasses = ConcurrentHashMap.newKeySet();
    static final Map<String, String> fieldWatches = new ConcurrentHashMap<>();     // class -> field

    static void exceptionClass(String name) {
        excClasses.add(name);
        for (ReferenceType t : vm.classesByName(name)) addExceptionRequest(t);
        ClassPrepareRequest r = vm.eventRequestManager().createClassPrepareRequest();
        r.addClassFilter(name);
        r.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        r.enable();
    }

    static void addExceptionRequest(ReferenceType t) {
        ExceptionRequest r = vm.eventRequestManager().createExceptionRequest(t, true, true);
        r.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        r.putProperty("class", t.name());
        r.enable();
    }

    static void fieldWatch(String cls, String field) {
        fieldWatches.put(cls, field);
        for (ReferenceType t : vm.classesByName(cls)) addFieldWatch(t, field);
        ClassPrepareRequest r = vm.eventRequestManager().createClassPrepareRequest();
        r.addClassFilter(cls);
        r.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        r.enable();
    }

    static void addFieldWatch(ReferenceType t, String field) {
        Field f = t.fieldByName(field);
        if (f == null) { event("ERR", "No field " + field + " in " + t.name()); return; }
        if (!vm.canWatchFieldModification()) { event("ERR", "This JVM cannot watch fields"); return; }
        ModificationWatchpointRequest r = vm.eventRequestManager().createModificationWatchpointRequest(f);
        r.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        r.enable();
    }

    static Value convert(Value v, Type target) {
        if (!(v instanceof PrimitiveValue pv) || target == null) return v;
        String n = target.name();
        switch (n) {
            case "int": return vm.mirrorOf(pv.intValue());
            case "long": return vm.mirrorOf(pv.longValue());
            case "double": return vm.mirrorOf(pv.doubleValue());
            case "float": return vm.mirrorOf(pv.floatValue());
            case "short": return vm.mirrorOf(pv.shortValue());
            case "byte": return vm.mirrorOf(pv.byteValue());
            case "char": return vm.mirrorOf(pv.charValue());
            case "boolean": return vm.mirrorOf(pv.booleanValue());
            default: return v;
        }
    }

    static void setVariable(ThreadReference t, int frameIdx, String name, String expr) throws Exception {
        Value v = new Eval(t, frameIdx, expr).evaluate();
        StackFrame f = t.frame(frameIdx);
        LocalVariable lv = null;
        try { lv = f.visibleVariableByName(name); } catch (AbsentInformationException e) { /* no locals info */ }
        if (lv != null) {
            Type tp = null;
            try { tp = lv.type(); } catch (ClassNotLoadedException e) { /* keep v */ }
            f.setValue(lv, convert(v, tp));
            return;
        }
        ObjectReference self = f.thisObject();
        ReferenceType rt = self != null ? self.referenceType() : f.location().declaringType();
        Field fd = rt.fieldByName(name);
        if (fd == null) throw new IllegalArgumentException("no variable or field " + name);
        Type tp = null;
        try { tp = fd.type(); } catch (ClassNotLoadedException e) { /* keep v */ }
        if (fd.isStatic()) ((ClassType) rt).setValue(fd, convert(v, tp));
        else self.setValue(fd, convert(v, tp));
    }

    static void cover(String classes) {
        coverage = true;
        EventRequestManager m = vm.eventRequestManager();
        for (String c : classes.split(",")) {
            if (c.isEmpty()) continue;
            covClasses.add(c);
            for (String f : new String[]{c, c + "$*"}) {
                ClassPrepareRequest r = m.createClassPrepareRequest();
                r.addClassFilter(f);
                r.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
                r.enable();
            }
        }
        for (ReferenceType t : vm.allClasses()) if (covered(t.name())) instrument(t);
    }

    static boolean covered(String n) {
        for (String c : covClasses) if (n.equals(c) || n.startsWith(c + "$")) return true;
        return false;
    }

    static void instrument(ReferenceType t) {
        if (!instrumented.add(t)) return;
        try {
            Map<Integer, Location> first = new TreeMap<>();
            for (Location l : t.allLineLocations()) first.putIfAbsent(l.lineNumber(), l);
            for (Location l : first.values()) {
                String sp;
                try { sp = l.sourcePath(); } catch (AbsentInformationException e) { continue; }
                covLines.computeIfAbsent(sp, k -> ConcurrentHashMap.newKeySet()).add(l.lineNumber());
                BreakpointRequest r = vm.eventRequestManager().createBreakpointRequest(l);
                r.setSuspendPolicy(EventRequest.SUSPEND_NONE);
                r.putProperty("covsrc", sp);
                r.enable();
            }
        } catch (AbsentInformationException | ClassNotPreparedException e) { /* no line info */ }
    }

    static void dumpCoverage() {
        if (!coverage) return;
        coverage = false;
        for (Map.Entry<String, Set<Integer>> e : covLines.entrySet()) {
            StringBuilder a = new StringBuilder(), b = new StringBuilder();
            for (int n : new TreeSet<>(e.getValue())) a.append(a.length() > 0 ? "," : "").append(n);
            for (int n : new TreeSet<>(covHits.getOrDefault(e.getKey(), Set.of()))) b.append(b.length() > 0 ? "," : "").append(n);
            event("COV", e.getKey(), a.toString(), b.toString());
        }
        event("COVDONE");
    }

    /** Record Karel's world after every command (karel.Karel with a static "state" field that has toMap()). */
    static void karelTrace(boolean on) {
        EventRequestManager m = vm.eventRequestManager();
        if (karelRequest != null) { m.deleteEventRequest(karelRequest); karelRequest = null; }
        if (!on) return;
        karelRequest = m.createMethodExitRequest();
        karelRequest.addClassFilter("karel.Karel");
        karelRequest.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        karelRequest.enable();
    }

    static String karelMap(ThreadReference t, ReferenceType k, String field) {
        try {
            Field f = k.fieldByName(field);
            if (f == null) return null;
            Value st = k.getValue(f);
            if (st instanceof ObjectReference o) {
                Value map = invoke(t, o, "toMap");
                if (map instanceof StringReference s) return s.value();
            }
        } catch (Exception e) { /* not the PROG1 Karel library */ }
        return null;
    }

    static void karelEvent(MethodExitEvent me) {
        Method m = me.method();
        if (!m.isStatic() || !m.isPublic() || !KAREL_COMMANDS.contains(m.name())) return;
        try {   // only commands called by the user's program, not the library's own nested calls
            if (me.thread().frameCount() > 1 && me.thread().frame(1).location().declaringType().name().equals("karel.Karel")) return;
        } catch (IncompatibleThreadStateException e) { return; }
        ReferenceType k = m.declaringType();
        String map = karelMap(me.thread(), k, "state");
        if (map == null) return;
        if (m.name().equals("openWorld")) {
            String goal = karelMap(me.thread(), k, "goal");
            String name = "";
            Field wf = k.fieldByName("worldName");
            if (wf != null && k.getValue(wf) instanceof StringReference s) name = s.value();
            event("KARELWORLD", name, goal == null ? "" : goal);
        }
        event("KAREL", m.name(), map);
    }

    /** Replaces the code of loaded classes: p = id, command, name, bytes (base64), name, bytes… */
    static int redefine(String[] p) throws Exception {
        if (!vm.canRedefineClasses()) throw new IllegalStateException("this JVM cannot replace classes");
        Map<ReferenceType, byte[]> classes = new HashMap<>();
        for (int i = 2; i + 1 < p.length; i += 2)
            for (ReferenceType t : vm.classesByName(p[i])) classes.put(t, Base64.getDecoder().decode(p[i + 1]));
        if (classes.isEmpty()) return 0;
        List<Bp> moved = new ArrayList<>();            // breakpoints belong to the old code
        for (Bp bp : breakpoints.values())
            for (ReferenceType t : classes.keySet())
                if (matches(t, bp.file, bp.pkg) && !moved.contains(bp)) moved.add(bp);
        for (Bp bp : moved) {
            for (BreakpointRequest r : bp.requests) vm.eventRequestManager().deleteEventRequest(r);
            bp.requests.clear();
            bp.verified = false;
        }
        try {
            vm.redefineClasses(classes);
        } catch (UnsupportedOperationException e) {
            throw new IllegalStateException("SCHEMA");
        } finally {
            List<ReferenceType> all = vm.allClasses();
            for (Bp bp : moved) {
                for (ReferenceType t : all) if (matches(t, bp.file, bp.pkg)) install(bp, t);
                reportBp(bp);
            }
        }
        return classes.size();
    }

    /** The breakpoints are set: a program that waits for the debugger at its start may begin. One that was running when the IDE
        attached may have come to a breakpoint already: it stays there. */
    static void begin() {
        synchronized (startLock) {
            begun = true;
            if (!waiting) return;
            waiting = false;
        }
        resume();
    }

    static void resume() {
        objects.clear();
        vm.resume();
    }

    /** The frame and those it called are dropped; the call is made again and the program stops at the start of the method. */
    static void restartFrame(ThreadReference t, int index) throws Exception {
        if (!vm.canPopFrames()) throw new IllegalStateException("this Java cannot drop frames");
        List<StackFrame> frames = t.frames();
        if (index < 0 || index + 1 >= frames.size()) throw new IllegalStateException("the first method of a thread cannot be started again");
        Method m = frames.get(index).location().method();
        if (m.isNative() || frames.get(index + 1).location().method().isNative())
            throw new IllegalStateException("a method called from native code cannot be started again");
        t.popFrames(frames.get(index));
        EventRequestManager erm = vm.eventRequestManager();
        for (StepRequest r : new ArrayList<>(erm.stepRequests())) erm.deleteEventRequest(r);
        MethodEntryRequest r = erm.createMethodEntryRequest();
        r.addThreadFilter(t);
        r.addClassFilter(m.declaringType());
        r.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        r.putProperty("restart", m);
        r.enable();
        resume();
    }

    static void step(long threadId, String kind) {
        ThreadReference t = thread(String.valueOf(threadId));
        EventRequestManager m = vm.eventRequestManager();
        for (StepRequest r : new ArrayList<>(m.stepRequests())) m.deleteEventRequest(r);
        int depth = kind.equals("into") ? StepRequest.STEP_INTO : kind.equals("out") ? StepRequest.STEP_OUT : StepRequest.STEP_OVER;
        StepRequest r = m.createStepRequest(t, StepRequest.STEP_LINE, depth);
        for (String ex : STEP_EXCLUDES) r.addClassExclusionFilter(ex);
        r.addCountFilter(1);
        r.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        r.enable();
        resume();
    }

    // ------------------------------------------------------------------ breakpoints
    static boolean matches(ReferenceType t, String file, String pkg) {
        try {
            if (!t.sourceName().equals(file)) return false;
        } catch (AbsentInformationException e) {
            return false;
        }
        String name = t.name();
        String tpkg = name.lastIndexOf('.') >= 0 ? name.substring(0, name.lastIndexOf('.')) : "";
        return tpkg.equals(pkg);
    }

    static void addBreakpoint(String file, String pkg, int line, String cond, String log) {
        Bp bp = new Bp();
        bp.file = file; bp.pkg = pkg; bp.line = line; bp.condition = cond.isBlank() ? null : cond; bp.log = log.isBlank() ? null : log;
        Bp old = breakpoints.put(bp.key(), bp);
        if (old != null) for (BreakpointRequest r : old.requests) vm.eventRequestManager().deleteEventRequest(r);
        ClassPrepareRequest cpr = vm.eventRequestManager().createClassPrepareRequest();
        cpr.addSourceNameFilter(file);
        cpr.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        cpr.enable();
        for (ReferenceType t : vm.allClasses()) if (matches(t, file, pkg)) install(bp, t);
        reportBp(bp);
    }

    static void removeBreakpoint(String file, String pkg, int line) {
        Bp bp = breakpoints.remove(file + "|" + pkg + "|" + line);
        if (bp != null) for (BreakpointRequest r : bp.requests) vm.eventRequestManager().deleteEventRequest(r);
    }

    static void install(Bp bp, ReferenceType t) {
        try {
            for (Location loc : t.locationsOfLine(bp.line)) {
                BreakpointRequest r = vm.eventRequestManager().createBreakpointRequest(loc);
                r.setSuspendPolicy(EventRequest.SUSPEND_ALL);
                r.putProperty("bp", bp);
                r.enable();
                bp.requests.add(r);
                bp.verified = true;
            }
        } catch (AbsentInformationException e) { /* compiled without -g */ }
    }

    static void reportBp(Bp bp) {
        boolean anyLoaded = false;
        for (ReferenceType t : vm.allClasses()) if (matches(t, bp.file, bp.pkg)) anyLoaded = true;
        event("BPSTATE", bp.file, bp.pkg, String.valueOf(bp.line), bp.verified ? "verified" : anyLoaded ? "invalid" : "pending");
    }

    static void runTo(String file, String pkg, int line) {
        EventRequestManager m = vm.eventRequestManager();
        if (runToRequest != null) { m.deleteEventRequest(runToRequest); runToRequest = null; }
        for (ReferenceType t : vm.allClasses()) {
            if (!matches(t, file, pkg)) continue;
            try {
                for (Location loc : t.locationsOfLine(line)) {
                    runToRequest = m.createBreakpointRequest(loc);
                    runToRequest.setSuspendPolicy(EventRequest.SUSPEND_ALL);
                    runToRequest.addCountFilter(1);
                    runToRequest.enable();
                    break;
                }
            } catch (AbsentInformationException e) { /* ignore */ }
            if (runToRequest != null) break;
        }
        resume();
    }

    // ------------------------------------------------------------------ events
    static void eventLoop() {
        EventQueue q = vm.eventQueue();
        try {
            while (true) {
                EventSet set = q.remove();
                boolean resume = true;
                for (Event e : set) {
                    if (e instanceof VMStartEvent) {
                        synchronized (startLock) {
                            resume = begun;             // the IDE resumes after sending breakpoints: it may have done so
                            waiting = !begun;
                        }
                        event("STARTED");
                    } else if (e instanceof ClassPrepareEvent cpe) {
                        ReferenceType t = cpe.referenceType();
                        if (coverage && covered(t.name())) instrument(t);
                        if (excClasses.contains(t.name())) addExceptionRequest(t);
                        if (fieldWatches.containsKey(t.name())) addFieldWatch(t, fieldWatches.get(t.name()));
                        for (Bp bp : breakpoints.values()) {
                            if (matches(t, bp.file, bp.pkg) && bp.requests.stream().noneMatch(r -> r.location().declaringType().equals(t))) {
                                boolean before = bp.verified;
                                install(bp, t);
                                if (bp.verified != before || !bp.verified) reportBp(bp);
                            }
                        }
                    } else if (e instanceof BreakpointEvent be) {
                        Object cs = be.request().getProperty("covsrc");
                        if (cs != null) {
                            covHits.computeIfAbsent((String) cs, k -> ConcurrentHashMap.newKeySet()).add(be.location().lineNumber());
                            try { vm.eventRequestManager().deleteEventRequest(be.request()); } catch (Exception ex) { /* gone */ }
                            continue;
                        }
                        Bp bp = (Bp) be.request().getProperty("bp");
                        if (be.request() == runToRequest) {
                            vm.eventRequestManager().deleteEventRequest(runToRequest);
                            runToRequest = null;
                        }
                        if (bp != null && bp.condition != null) {
                            try {
                                Value v = new Eval(be.thread(), 0, bp.condition).evaluate();
                                if (v instanceof BooleanValue bv && !bv.value()) continue;
                            } catch (Exception ex) {
                                event("ERR", "Breakpoint condition '" + bp.condition + "' failed: " + ex.getMessage());
                            }
                        }
                        if (bp != null && bp.log != null) {   // a logpoint: what it prints, and the program goes on
                            String text;
                            try {
                                Value v = new Eval(be.thread(), 0, bp.log).evaluate();
                                text = bp.log + " = " + (v == null ? "null" : v instanceof StringReference s ? s.value() : v.toString());
                            } catch (Exception ex) {
                                text = bp.log + ": " + ex.getMessage();
                            }
                            String src = "";
                            try { src = be.location().sourcePath(); } catch (AbsentInformationException ex) { /* no debug info */ }
                            event("LOG", src, String.valueOf(be.location().lineNumber()), text);
                            continue;
                        }
                        resume = false;
                        currentThread = be.thread();
                        suspended(be.thread(), "breakpoint", be.location(), "");
                    } else if (e instanceof StepEvent se) {
                        vm.eventRequestManager().deleteEventRequest(se.request());
                        resume = false;
                        currentThread = se.thread();
                        suspended(se.thread(), "step", se.location(), "");
                    } else if (e instanceof ExceptionEvent ee) {
                        resume = false;
                        currentThread = ee.thread();
                        String msg = ee.exception().referenceType().name();
                        try {
                            Value m = invoke(ee.thread(), ee.exception(), "getMessage");
                            if (m instanceof StringReference s) msg += ": " + s.value();
                        } catch (Exception ex) { /* ignore */ }
                        suspended(ee.thread(), "exception", ee.location(), msg);
                    } else if (e instanceof ModificationWatchpointEvent mw) {
                        resume = false;
                        currentThread = mw.thread();
                        Value old = mw.valueCurrent(), nv = mw.valueToBe();
                        suspended(mw.thread(), "breakpoint", mw.location(), mw.field().name() + " changes: " +
                                (old == null ? "null" : old.toString()) + " → " + (nv == null ? "null" : nv.toString()));
                    } else if (e instanceof MethodEntryEvent ment && ment.request().getProperty("restart") != null) {
                        if (!ment.method().equals(ment.request().getProperty("restart"))) continue;
                        vm.eventRequestManager().deleteEventRequest(ment.request());
                        resume = false;
                        currentThread = ment.thread();
                        suspended(ment.thread(), "step", ment.location(), "");
                    } else if (e instanceof MethodExitEvent me) {
                        karelEvent(me);
                    } else if (e instanceof VMDeathEvent || e instanceof VMDisconnectEvent) {
                        dumpCoverage();
                        event("TERMINATED");
                        return;
                    }
                }
                if (resume) set.resume();
            }
        } catch (InterruptedException | VMDisconnectedException ex) {
            dumpCoverage();
            event("TERMINATED");
        }
    }

    static void suspended(ThreadReference t, String reason, Location loc, String extra) {
        objects.clear();
        String src = "", cls = "", method = "";
        int line = -1;
        if (loc != null) {
            try { src = loc.sourcePath(); } catch (AbsentInformationException e) { /* no info */ }
            cls = loc.declaringType().name();
            method = loc.method().name();
            line = loc.lineNumber();
        }
        event("SUSPENDED", t == null ? "0" : String.valueOf(t.uniqueID()), reason, src, String.valueOf(line), cls, method, extra);
    }

    // ------------------------------------------------------------------ values
    static Value invoke(ThreadReference t, ObjectReference o, String name) throws Exception {
        List<Method> ms = o.referenceType().methodsByName(name);
        for (Method m : ms) {
            if (m.argumentTypeNames().isEmpty()) return o.invokeMethod(t, m, List.of(), ObjectReference.INVOKE_SINGLE_THREADED);
        }
        return null;
    }

    static String[] varRow(String name, String type, Value v, ThreadReference t) {
        String id = "", value;
        boolean children = false;
        if (v == null) value = "null";
        else if (v instanceof StringReference s) value = quote(s.value());
        else if (v instanceof CharValue c) value = "'" + c.value() + "'";
        else if (v instanceof PrimitiveValue) value = v.toString();
        else if (v instanceof ArrayReference a) {
            id = register(a);
            children = a.length() > 0;
            StringBuilder b = new StringBuilder(shortType(a.type().name()).replace("[]", "[" + a.length() + "]") + " {");
            int n = Math.min(a.length(), 12);
            List<Value> vals = n > 0 ? a.getValues(0, n) : List.of();
            for (int i = 0; i < n; i++) {
                if (i > 0) b.append(", ");
                Value e = vals.get(i);
                b.append(e == null ? "null" : e instanceof StringReference s ? quote(s.value()) : e instanceof PrimitiveValue ? e.toString() : shortType(e.type().name()));
            }
            if (a.length() > n) b.append(", …");
            value = b.append("}").toString();
        } else if (v instanceof ObjectReference o) {
            id = register(o);
            value = describe(o, t);
            children = true;
        } else value = v.toString();
        return new String[]{"V", id, name, shortType(type), value, children ? "1" : "0"};
    }

    static String register(ObjectReference o) {
        objects.put(o.uniqueID(), o);
        return String.valueOf(o.uniqueID());
    }

    static String shortType(String t) {
        return t.replaceAll("\\b(?:[a-z_][\\w]*\\.)+", "").replace('$', '.');
    }

    static String quote(String s) {
        String q = s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n");
        return "\"" + (q.length() > 300 ? q.substring(0, 300) + "…" : q) + "\"";
    }

    static boolean isA(ReferenceType t, String iface) {
        if (t instanceof ClassType ct) {
            for (InterfaceType i : ct.allInterfaces()) if (i.name().equals(iface)) return true;
        }
        return false;
    }

    static String describe(ObjectReference o, ThreadReference t) {
        ReferenceType rt = o.referenceType();
        String name = shortType(rt.name());
        try {
            if (rt.name().startsWith("java.lang.") && (rt.name().endsWith("Integer") || rt.name().endsWith("Long") || rt.name().endsWith("Double")
                    || rt.name().endsWith("Float") || rt.name().endsWith("Short") || rt.name().endsWith("Byte") || rt.name().endsWith("Boolean")
                    || rt.name().endsWith("Character"))) {
                Field f = rt.fieldByName("value");
                if (f != null) return String.valueOf(o.getValue(f));
            }
            if (rt instanceof ClassType ct && ct.isEnum()) {
                Field f = rt.fieldByName("name");
                Value n = f == null ? null : o.getValue(f);
                if (n instanceof StringReference s) return name + "." + s.value();
            }
            if (isA(rt, "java.util.Collection") || isA(rt, "java.util.Map")) {
                Value size = invoke(t, o, "size");
                return name + " size = " + size;
            }
            Method ts = rt.methodsByName("toString", "()Ljava/lang/String;").stream().findFirst().orElse(null);
            if (ts != null && !ts.declaringType().name().equals("java.lang.Object")) {
                Value s = o.invokeMethod(t, ts, List.of(), ObjectReference.INVOKE_SINGLE_THREADED);
                if (s instanceof StringReference str) {
                    String text = str.value();
                    return "{" + name + "} " + (text.length() > 200 ? text.substring(0, 200) + "…" : text);
                }
            }
        } catch (Exception e) { /* fall through */ }
        return "{" + name + "@" + o.uniqueID() + "}";
    }

    static void children(ThreadReference t, long id, List<String[]> rows) throws Exception {
        ObjectReference o = objects.get(id);
        if (o == null) throw new IllegalStateException("object is no longer available (program resumed)");
        if (o instanceof ArrayReference a) {
            int n = Math.min(a.length(), 500);
            List<Value> vals = n > 0 ? a.getValues(0, n) : List.of();
            String et = shortType(a.type().name().replaceFirst("\\[\\]$", ""));
            for (int i = 0; i < n; i++) rows.add(varRow("[" + i + "]", et, vals.get(i), t));
            if (a.length() > n) rows.add(new String[]{"V", "", "…", "", (a.length() - n) + " more elements", "0"});
            return;
        }
        ReferenceType rt = o.referenceType();
        if (isA(rt, "java.util.Collection")) {
            Value arr = invoke(t, o, "toArray");
            if (arr instanceof ArrayReference a) {
                int n = Math.min(a.length(), 500);
                for (int i = 0; i < n; i++) rows.add(varRow("[" + i + "]", "Object", a.getValue(i), t));
                return;
            }
        }
        if (isA(rt, "java.util.Map")) {
            Value es = invoke(t, o, "entrySet");
            if (es instanceof ObjectReference set) {
                Value arr = invoke(t, set, "toArray");
                if (arr instanceof ArrayReference a) {
                    for (int i = 0; i < Math.min(a.length(), 500); i++) {
                        Value e = a.getValue(i);
                        if (e instanceof ObjectReference entry) {
                            Value k = invoke(t, entry, "getKey"), v = invoke(t, entry, "getValue");
                            String key = k instanceof StringReference s ? quote(s.value()) : k == null ? "null" : k instanceof ObjectReference ko ? describe(ko, t) : k.toString();
                            rows.add(varRow(key, v == null ? "null" : v.type().name(), v, t));
                        }
                    }
                    return;
                }
            }
        }
        List<Field> fields = rt instanceof ClassType ? ((ClassType) rt).allFields() : rt.fields();
        Map<Field, Value> vals = o.getValues(fields);
        for (Field f : fields) {
            if (f.isStatic()) continue;
            rows.add(varRow(f.name(), f.typeName(), vals.get(f), t));
        }
    }

    // ------------------------------------------------------------------ expression evaluation
    /** Small Java expression evaluator: literals, variables, fields, array access, method calls, operators. */
    static final class Eval {
        final ThreadReference thread;
        final int frameIndex;
        final String src;
        int pos;

        Eval(ThreadReference t, int frame, String src) { this.thread = t; this.frameIndex = frame; this.src = src.trim(); }

        StackFrame frame() throws IncompatibleThreadStateException { return thread.frame(frameIndex); }

        Value evaluate() throws Exception {
            Value v = or();
            skip();
            if (pos < src.length()) throw new IllegalArgumentException("unexpected '" + src.substring(pos) + "'");
            return v;
        }

        void skip() { while (pos < src.length() && Character.isWhitespace(src.charAt(pos))) pos++; }
        boolean eat(String s) {
            skip();
            if (src.startsWith(s, pos)) {
                if (Character.isLetter(s.charAt(0)) && pos + s.length() < src.length() && Character.isJavaIdentifierPart(src.charAt(pos + s.length()))) return false;
                pos += s.length(); return true;
            }
            return false;
        }

        Value or() throws Exception {
            Value l = and();
            while (eat("||")) { if (truth(l)) { and(); l = vm.mirrorOf(true); } else l = vm.mirrorOf(truth(and())); }
            return l;
        }
        Value and() throws Exception {
            Value l = eq();
            while (eat("&&")) { if (!truth(l)) { eq(); l = vm.mirrorOf(false); } else l = vm.mirrorOf(truth(eq())); }
            return l;
        }
        Value eq() throws Exception {
            Value l = rel();
            while (true) {
                if (eat("==")) l = vm.mirrorOf(equal(l, rel()));
                else if (eat("!=")) l = vm.mirrorOf(!equal(l, rel()));
                else return l;
            }
        }
        Value rel() throws Exception {
            Value l = add();
            while (true) {
                skip();
                if (eat("<=")) l = vm.mirrorOf(num(l) <= num(add()));
                else if (eat(">=")) l = vm.mirrorOf(num(l) >= num(add()));
                else if (eat("<")) l = vm.mirrorOf(num(l) < num(add()));
                else if (eat(">")) l = vm.mirrorOf(num(l) > num(add()));
                else if (eat("instanceof")) { String type = ident(); l = vm.mirrorOf(l instanceof ObjectReference o && (o.referenceType().name().equals(type) || o.referenceType().name().endsWith("." + type))); }
                else return l;
            }
        }
        Value add() throws Exception {
            Value l = mul();
            while (true) {
                if (eat("+")) {
                    Value r = mul();
                    if (l instanceof StringReference || r instanceof StringReference) l = vm.mirrorOf(str(l) + str(r));
                    else l = arith(l, r, '+');
                } else if (eat("-")) l = arith(l, mul(), '-');
                else return l;
            }
        }
        Value mul() throws Exception {
            Value l = unary();
            while (true) {
                if (eat("*")) l = arith(l, unary(), '*');
                else if (eat("/")) l = arith(l, unary(), '/');
                else if (eat("%")) l = arith(l, unary(), '%');
                else return l;
            }
        }
        Value unary() throws Exception {
            if (eat("!")) return vm.mirrorOf(!truth(unary()));
            if (eat("-")) return arith(vm.mirrorOf(0), unary(), '-');
            return postfix(primary());
        }

        Object current; // ReferenceType for static access

        Value primary() throws Exception {
            skip();
            current = null;
            if (eat("(")) { Value v = or(); expect(")"); return v; }
            if (pos < src.length() && src.charAt(pos) == '"') {
                StringBuilder b = new StringBuilder(); pos++;
                while (pos < src.length() && src.charAt(pos) != '"') {
                    char c = src.charAt(pos++);
                    if (c == '\\' && pos < src.length()) { char n = src.charAt(pos++); b.append(n == 'n' ? '\n' : n == 't' ? '\t' : n); }
                    else b.append(c);
                }
                pos++;
                return vm.mirrorOf(b.toString());
            }
            if (pos < src.length() && src.charAt(pos) == '\'') {
                char c = src.charAt(pos + 1); pos += 3; return vm.mirrorOf(c);
            }
            if (pos < src.length() && Character.isDigit(src.charAt(pos))) {
                int s = pos;
                while (pos < src.length() && (Character.isLetterOrDigit(src.charAt(pos)) || src.charAt(pos) == '.' || src.charAt(pos) == '_')) pos++;
                String n = src.substring(s, pos).replace("_", "");
                if (n.endsWith("L") || n.endsWith("l")) return vm.mirrorOf(Long.parseLong(n.substring(0, n.length() - 1)));
                if (n.contains(".") || n.endsWith("d") || n.endsWith("D") || n.endsWith("f") || n.endsWith("F")) return vm.mirrorOf(Double.parseDouble(n.replaceAll("[dDfF]$", "")));
                return vm.mirrorOf(Integer.parseInt(n));
            }
            String name = ident();
            switch (name) {
                case "true": return vm.mirrorOf(true);
                case "false": return vm.mirrorOf(false);
                case "null": return null;
                case "this": return frame().thisObject();
                default: break;
            }
            skip();
            if (pos < src.length() && src.charAt(pos) == '(') {   // unqualified method call
                List<Value> args = args();
                ObjectReference self = frame().thisObject();
                ReferenceType type = frame().location().declaringType();
                return call(self, type, name, args);
            }
            StackFrame f = frame();
            LocalVariable lv = null;
            try { lv = f.visibleVariableByName(name); } catch (AbsentInformationException e) { /* no locals */ }
            if (lv != null) return f.getValue(lv);
            ObjectReference self = f.thisObject();
            ReferenceType type = f.location().declaringType();
            Field fld = type.fieldByName(name);
            if (fld != null) return fld.isStatic() ? type.getValue(fld) : self.getValue(fld);
            ReferenceType cls = findClass(name);
            if (cls != null) { current = cls; return null; }
            throw new IllegalArgumentException("cannot find symbol '" + name + "'");
        }

        ReferenceType findClass(String name) throws Exception {
            String pkg = frame().location().declaringType().name();
            pkg = pkg.lastIndexOf('.') >= 0 ? pkg.substring(0, pkg.lastIndexOf('.') + 1) : "";
            for (String cand : new String[]{name, pkg + name, "java.lang." + name, "java.util." + name}) {
                List<ReferenceType> l = vm.classesByName(cand);
                if (!l.isEmpty()) return l.get(0);
            }
            return null;
        }

        Value postfix(Value v) throws Exception {
            while (true) {
                if (eat(".")) {
                    String name = ident();
                    skip();
                    if (pos < src.length() && src.charAt(pos) == '(') {
                        List<Value> args = args();
                        if (current instanceof ReferenceType rt) { v = call(null, rt, name, args); current = null; }
                        else if (v instanceof ObjectReference o) v = call(o, o.referenceType(), name, args);
                        else throw new IllegalArgumentException("cannot call " + name + "() on " + v);
                    } else if (v instanceof ArrayReference a && name.equals("length")) {
                        v = vm.mirrorOf(a.length());
                    } else if (current instanceof ReferenceType rt) {
                        Field f = rt.fieldByName(name);
                        if (f == null) throw new IllegalArgumentException("no static field " + name);
                        v = rt.getValue(f); current = null;
                    } else if (v instanceof ObjectReference o) {
                        Field f = o.referenceType().fieldByName(name);
                        if (f == null) throw new IllegalArgumentException("no field " + name);
                        v = o.getValue(f);
                    } else throw new IllegalArgumentException("cannot access ." + name);
                } else if (eat("[")) {
                    Value idx = or();
                    expect("]");
                    if (!(v instanceof ArrayReference a)) throw new IllegalArgumentException("not an array");
                    v = a.getValue((int) num(idx));
                } else return v;
            }
        }

        List<Value> args() throws Exception {
            expect("(");
            List<Value> a = new ArrayList<>();
            if (eat(")")) return a;
            do { a.add(or()); } while (eat(","));
            expect(")");
            return a;
        }

        Value call(ObjectReference o, ReferenceType type, String name, List<Value> args) throws Exception {
            List<Method> ms = type.methodsByName(name);
            for (Method m : ms) {
                if (m.argumentTypeNames().size() != args.size()) continue;
                if (o == null || m.isStatic()) {
                    if (type instanceof ClassType ct) return ct.invokeMethod(thread, m, args, ObjectReference.INVOKE_SINGLE_THREADED);
                } else {
                    return o.invokeMethod(thread, m, args, ObjectReference.INVOKE_SINGLE_THREADED);
                }
            }
            throw new IllegalArgumentException("no method " + name + " with " + args.size() + " argument(s)");
        }

        String ident() {
            skip();
            int s = pos;
            while (pos < src.length() && Character.isJavaIdentifierPart(src.charAt(pos))) pos++;
            if (s == pos) throw new IllegalArgumentException("expected a name at '" + src.substring(s) + "'");
            return src.substring(s, pos);
        }

        void expect(String s) { if (!eat(s)) throw new IllegalArgumentException("expected '" + s + "'"); }

        boolean truth(Value v) {
            if (v instanceof BooleanValue b) return b.value();
            throw new IllegalArgumentException("not a boolean: " + v);
        }

        double num(Value v) throws Exception {
            if (v instanceof PrimitiveValue p && !(v instanceof BooleanValue)) return p.doubleValue();
            if (v instanceof ObjectReference o) {
                Field f = o.referenceType().fieldByName("value");
                if (f != null && o.getValue(f) instanceof PrimitiveValue p) return p.doubleValue();
            }
            throw new IllegalArgumentException("not a number: " + v);
        }

        boolean integral(Value v) {
            return v instanceof IntegerValue || v instanceof LongValue || v instanceof ShortValue || v instanceof ByteValue || v instanceof CharValue;
        }

        Value arith(Value l, Value r, char op) throws Exception {
            if (integral(l) && integral(r)) {
                long a = ((PrimitiveValue) l).longValue(), b = ((PrimitiveValue) r).longValue();
                long res = switch (op) { case '+' -> a + b; case '-' -> a - b; case '*' -> a * b; case '/' -> a / b; default -> a % b; };
                return (l instanceof LongValue || r instanceof LongValue) ? vm.mirrorOf(res) : vm.mirrorOf((int) res);
            }
            double a = num(l), b = num(r);
            double res = switch (op) { case '+' -> a + b; case '-' -> a - b; case '*' -> a * b; case '/' -> a / b; default -> a % b; };
            return vm.mirrorOf(res);
        }

        boolean equal(Value a, Value b) throws Exception {
            if (a == null || b == null) return a == b;
            if (a instanceof PrimitiveValue && b instanceof PrimitiveValue) {
                if (a instanceof BooleanValue x && b instanceof BooleanValue y) return x.value() == y.value();
                return num(a) == num(b);
            }
            if (a instanceof StringReference x && b instanceof StringReference y) return x.value().equals(y.value());
            return a.equals(b);
        }

        String str(Value v) throws Exception {
            if (v == null) return "null";
            if (v instanceof StringReference s) return s.value();
            if (v instanceof ObjectReference o) {
                Value s = invoke(thread, o, "toString");
                return s instanceof StringReference sr ? sr.value() : o.toString();
            }
            return v.toString();
        }
    }
}
