class TerminalIdea < Formula
  desc "Terminal IDE in the style of IntelliJ IDEA for Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript and assembly"
  homepage "https://github.com/BooperFlow/terminal-idea"
  url "https://github.com/BooperFlow/terminal-idea/archive/refs/tags/v2.8.0.tar.gz"
  sha256 "88460355f10bffa84b7d8f43ce337bda728de4d79d08b86e3f2f555376a12d1f"
  version "2.8.0"

  depends_on "openjdk"
  depends_on "python@3.13"

  def install
    libexec.install "tidea"
    (bin/"tidea").write <<~EOS
      #!/bin/bash
      export JAVA_HOME="${JAVA_HOME:-#{Formula["openjdk"].opt_libexec}/openjdk.jdk/Contents/Home}"
      export PYTHONPATH="#{libexec}${PYTHONPATH:+:$PYTHONPATH}"
      exec "#{Formula["python@3.13"].opt_bin}/python3.13" -m tidea "$@"
    EOS
  end

  def caveats
    <<~EOS
      Compilers and tools are used from your system when present: gcc/clang, rustc/cargo, go, node, kotlinc, git.
      Optional language servers: brew install llvm (clangd) python-lsp-server rust-analyzer gopls
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/tidea --version")
  end
end
