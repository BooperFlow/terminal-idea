import com.sun.source.util.JavacTask;

import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.SimpleJavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.PrintStream;
import java.io.StringWriter;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.lang.reflect.Type;
import java.net.URI;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystem;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Enumeration;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.jar.JarEntry;
import java.util.jar.JarFile;
import java.util.stream.Stream;

/**
 * Background helper process for Terminal IDEA.
 * Line protocol: one tab-separated, escaped request per line; response rows end with "END".
 */
public class IdeaHelper {
    private static PrintStream out;

    public static void main(String[] args) throws Exception {
        out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, StandardCharsets.UTF_8);
        System.setOut(new PrintStream(OutputStream.nullOutputStream()));
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        // "#<id>\t<request>": answered in a thread of its own, every line of the answer marked "#<id>\t", so a quick question
        // (the members of a class while typing) does not wait for a long one (checking a big project)
        java.util.concurrent.ExecutorService pool = java.util.concurrent.Executors.newCachedThreadPool(r -> {
            Thread t = new Thread(r, "request");
            t.setDaemon(true);
            return t;
        });
        String line;
        while ((line = in.readLine()) != null) {
            if (line.startsWith("#") && line.indexOf('\t') > 0) {
                String id = line.substring(1, line.indexOf('\t'));
                String request = line.substring(line.indexOf('\t') + 1);
                pool.execute(() -> {
                    StringBuilder r = new StringBuilder();
                    reply.set(r);
                    try {
                        answer(fields(request));
                    } finally {
                        reply.remove();
                    }
                    StringBuilder block = new StringBuilder(r.length() + 64);
                    for (int start = 0, end; start < r.length(); start = end + 1) {     // every line of the answer ends with \n
                        end = r.indexOf("\n", start);
                        block.append('#').append(id).append('\t').append(r, start, end).append('\n');
                    }
                    block.append('#').append(id).append("\tEND\n");
                    synchronized (out) {
                        out.print(block);
                        out.flush();
                    }
                });
                continue;
            }
            String[] p = fields(line);
            if (p[0].equals("QUIT")) {
                synchronized (out) { out.println("END"); out.flush(); }
                return;
            }
            synchronized (out) {
                answer(p);
                out.println("END");
                out.flush();
            }
        }
    }

    private static final ThreadLocal<StringBuilder> reply = new ThreadLocal<>();
    static final String LOMBOK = "lombok.launch.AnnotationProcessorHider$AnnotationProcessor";   // lombok.PROCESSOR

    static String[] fields(String line) {
        String[] p = line.split("\t", -1);
        for (int i = 0; i < p.length; i++) p[i] = unesc(p[i]);
        return p;
    }

    static void answer(String[] p) {
        try {
            switch (p[0]) {
                case "PING" -> emit("PONG", System.getProperty("java.version"));
                case "CHECK" -> compile(p, false);
                case "BUILD" -> compile(p, true);
                case "MEMBERS" -> members(p);
                case "CLASSES" -> classes(p);
                default -> emit("X", "unknown command " + p[0]);
            }
        } catch (Throwable t) {
            emit("X", t.toString());
        }
    }

    static String esc(String s) {
        if (s == null) return "";
        StringBuilder b = new StringBuilder(s.length() + 8);
        for (char c : s.toCharArray()) {
            switch (c) {
                case '\\' -> b.append("\\\\");
                case '\t' -> b.append("\\t");
                case '\n' -> b.append("\\n");
                case '\r' -> { }
                default -> b.append(c);
            }
        }
        return b.toString();
    }

    static String unesc(String s) {
        if (s.indexOf('\\') < 0) return s;
        StringBuilder b = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\' && i + 1 < s.length()) {
                char n = s.charAt(++i);
                b.append(n == 't' ? '\t' : n == 'n' ? '\n' : n);
            } else b.append(c);
        }
        return b.toString();
    }

    static void emit(String... fields) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < fields.length; i++) {
            if (i > 0) b.append('\t');
            b.append(esc(fields[i]));
        }
        StringBuilder r = reply.get();
        if (r != null) r.append(b).append('\n');           // a request of its own thread: its answer is written at once at the end
        else out.println(b);
    }

    /** Source file whose text comes from an unsaved editor buffer but which reports the real path. */
    static final class Src extends SimpleJavaFileObject {
        final String text;
        Src(URI uri, String text) { super(uri, Kind.SOURCE); this.text = text; }
        @Override public CharSequence getCharContent(boolean ignoreEncodingErrors) { return text; }
    }

    // CHECK/BUILD <classpath> <outdir> <release> (<realPath> <contentPath>)*
    static void compile(String[] p, boolean build) throws Exception {
        long t0 = System.currentTimeMillis();
        JavaCompiler jc = ToolProvider.getSystemJavaCompiler();
        if (jc == null) { emit("X", "No Java compiler available (install a JDK)"); return; }
        DiagnosticCollector<JavaFileObject> dc = new DiagnosticCollector<>();
        StandardJavaFileManager fm = jc.getStandardFileManager(dc, Locale.ENGLISH, StandardCharsets.UTF_8);
        List<JavaFileObject> units = new ArrayList<>();
        for (int i = 4; i + 1 < p.length; i += 2) {
            String real = p[i], content = p[i + 1];
            if (content.isEmpty()) {
                for (JavaFileObject f : fm.getJavaFileObjects(real)) units.add(f);
            } else {
                units.add(new Src(Paths.get(real).toUri(), Files.readString(Paths.get(content), StandardCharsets.UTF_8)));
            }
        }
        if (units.isEmpty()) { emit("OK", "true", "0"); return; }
        List<String> opts = new ArrayList<>(List.of(
                "-encoding", "UTF-8", "-g",
                "-Xlint:all,-serial,-processing,-classfile,-path,-options"
                        + (Runtime.version().feature() >= 21 ? ",-this-escape" : ""),   // javac 17 does not know it
                "-Xmaxerrs", "1000", "-Xmaxwarns", "1000"));
        if (!p[1].isEmpty()) { opts.add("-cp"); opts.add(p[1]); }
        // p[3]: extra javac flags, e.g. "--release 25 --enable-preview"; only those the IDE itself makes are taken: a flag that
        // came from a project (a processor or plugin of its jars, an @argument file) could run its code
        if (!p[3].isBlank()) {
            String[] f = p[3].trim().split("\\s+");
            for (int i = 0; i < f.length; i++) {
                if (f[i].equals("--enable-preview")) opts.add(f[i]);
                else if (f[i].equals("--release") && i + 1 < f.length && f[i + 1].matches("\\d{1,2}")) { opts.add(f[i]); opts.add(f[++i]); }
                else if (f[i].equals("-processor") && i + 1 < f.length && f[i + 1].equals(LOMBOK)) { opts.add(f[i]); opts.add(f[++i]); }
                else emit("W", "a javac flag that the IDE does not make was left out: " + f[i]);   // W: not an error of the check
            }
        }
        // only the processor the IDE asks for (Lombok) runs; it is loaded from the classpath
        boolean processor = opts.contains("-processor");
        if (!processor) opts.add("-proc:none");
        Path scratch = null;
        if (build) {
            Files.createDirectories(Paths.get(p[2]));
            opts.add("-d"); opts.add(p[2]);
        } else if (processor) {   // files written by the processor must not land in the working directory
            scratch = Files.createTempDirectory("tidea-apt");
            opts.add("-d"); opts.add(scratch.toString());
        }
        StringWriter sink = new StringWriter();
        JavacTask task = (JavacTask) jc.getTask(sink, fm, dc, opts, null, units);
        boolean ok;
        try {
            if (build) {
                ok = task.call();
            } else {
                task.analyze();
                ok = true;
            }
        } catch (RuntimeException | Error e) {
            if (!processor) throw e;
            Throwable c = e.getCause() == null ? e : e.getCause();
            emit("X", "Lombok failed on Java " + System.getProperty("java.version") + " (a newer Lombok may be needed): " + c);
            return;
        } finally {
            if (scratch != null) deleteTree(scratch);
        }
        for (Diagnostic<? extends JavaFileObject> d : dc.getDiagnostics()) {
            if (d.getKind() == Diagnostic.Kind.NOTE) continue;
            if (d.getKind() == Diagnostic.Kind.ERROR) ok = false;
            String path = "";
            if (d.getSource() != null) {
                try { path = Paths.get(d.getSource().toUri()).toString(); } catch (Exception e) { path = d.getSource().getName(); }
            }
            long pos = d.getPosition(), start = d.getStartPosition(), end = d.getEndPosition();
            long len = (end != Diagnostic.NOPOS && pos != Diagnostic.NOPOS && end > pos) ? end - pos : 1;
            emit("D", d.getKind().name(), path, String.valueOf(d.getLineNumber()),
                    String.valueOf(d.getColumnNumber()), String.valueOf(len), d.getMessage(Locale.ENGLISH),
                    d.getCode() == null ? "" : d.getCode());
        }
        fm.close();
        emit("OK", String.valueOf(ok), String.valueOf(System.currentTimeMillis() - t0));
    }

    static void deleteTree(Path dir) throws Exception {
        try (Stream<Path> s = Files.walk(dir)) {
            for (Path f : s.sorted(Comparator.reverseOrder()).toList()) Files.deleteIfExists(f);
        }
    }

    static ClassLoader loader(String cp) throws Exception {
        if (cp == null || cp.isEmpty()) return ClassLoader.getSystemClassLoader();
        List<URL> urls = new ArrayList<>();
        for (String part : cp.split(File.pathSeparator)) {
            if (!part.isEmpty()) urls.add(Paths.get(part).toUri().toURL());
        }
        return new URLClassLoader(urls.toArray(new URL[0]), ClassLoader.getSystemClassLoader());
    }

    static String simple(Type t) {
        String n = t.getTypeName().replace('$', '.');
        return n.replaceAll("\\b(?:[a-z_][\\w]*\\.)+", "");
    }

    static String erasure(Class<?> c) {
        if (c.isArray()) return erasure(c.getComponentType()) + "[]";
        return c.getName();
    }

    // MEMBERS <classpath> <fqcn>
    static void members(String[] p) throws Exception {
        ClassLoader cl = loader(p[1]);
        Class<?> c = Class.forName(p[2], false, cl);
        StringBuilder tps = new StringBuilder();
        for (var tv : c.getTypeParameters()) { if (tps.length() > 0) tps.append(','); tps.append(tv.getName()); }
        emit("T", c.isInterface() ? "interface" : c.isEnum() ? "enum" : c.isRecord() ? "record" : "class",
                c.getSuperclass() == null ? "" : c.getSuperclass().getName(), tps.toString());
        Set<String> seen = new LinkedHashSet<>();
        for (Method m : c.getMethods()) {
            if (m.isSynthetic() || m.isBridge()) continue;
            StringBuilder params = new StringBuilder();
            Type[] ps = m.getGenericParameterTypes();
            for (int i = 0; i < ps.length; i++) {
                if (i > 0) params.append(", ");
                String s = simple(ps[i]);
                if (m.isVarArgs() && i == ps.length - 1 && s.endsWith("[]")) s = s.substring(0, s.length() - 2) + "...";
                params.append(s);
            }
            String key = m.getName() + "(" + params + ")";
            if (!seen.add(key)) continue;
            emit("M", m.getName(), params.toString(), simple(m.getGenericReturnType()),
                    erasure(m.getReturnType()), Modifier.isStatic(m.getModifiers()) ? "1" : "0",
                    String.valueOf(ps.length));
        }
        for (Field f : c.getFields()) {
            emit("F", f.getName(), simple(f.getGenericType()), erasure(f.getType()),
                    Modifier.isStatic(f.getModifiers()) ? "1" : "0");
        }
        for (Class<?> inner : c.getClasses()) {
            emit("I", inner.getSimpleName(), inner.getName());
        }
    }

    static boolean isPublic(String fqcn) {
        try {
            return Modifier.isPublic(Class.forName(fqcn, false, ClassLoader.getPlatformClassLoader()).getModifiers());
        } catch (Throwable t) {
            return false;
        }
    }

    static boolean wanted(String fqcn) {
        if (fqcn.contains("$") || fqcn.endsWith("module-info") || fqcn.endsWith("package-info")) return false;
        return (fqcn.startsWith("java.") || fqcn.startsWith("javax.")) && !fqcn.contains(".internal.");
    }

    // CLASSES <classpath>
    static void classes(String[] p) throws Exception {
        FileSystem jrt = FileSystems.getFileSystem(URI.create("jrt:/"));
        String[] mods = {"java.base", "java.desktop", "java.sql", "java.net.http", "java.logging",
                "java.xml", "java.datatransfer", "java.prefs", "java.scripting", "java.management"};
        for (String m : mods) {
            Path root = jrt.getPath("/modules", m);
            if (!Files.exists(root)) continue;
            try (Stream<Path> s = Files.walk(root)) {
                s.forEach(f -> {
                    String n = root.relativize(f).toString();
                    if (!n.endsWith(".class")) return;
                    String fq = n.substring(0, n.length() - 6).replace('/', '.');
                    if (wanted(fq) && isPublic(fq)) emit("C", fq);
                });
            }
        }
        if (p.length > 1 && !p[1].isEmpty()) {
            for (String part : p[1].split(File.pathSeparator)) {
                if (!part.endsWith(".jar") || !Files.exists(Paths.get(part))) continue;
                try (JarFile jar = new JarFile(part)) {
                    Enumeration<JarEntry> en = jar.entries();
                    while (en.hasMoreElements()) {
                        String n = en.nextElement().getName();
                        if (!n.endsWith(".class") || n.contains("$") || n.startsWith("META-INF")) continue;
                        String fq = n.substring(0, n.length() - 6).replace('/', '.');
                        if (!fq.endsWith("module-info") && !fq.endsWith("package-info")) emit("C", fq);
                    }
                }
            }
        }
    }
}
