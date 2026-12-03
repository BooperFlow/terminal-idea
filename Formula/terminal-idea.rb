class TerminalIdea < Formula
  desc "Terminal IDE in the style of IntelliJ IDEA for Java, Kotlin, C, C++, Python, Rust, Go, JavaScript and TypeScript"
  homepage "https://github.com/BooperFlow/terminal-idea"
  url "https://github.com/BooperFlow/terminal-idea/archive/refs/tags/v2.3.0.tar.gz"
  sha256 "489cc3e55380612b99831780cf154e699b6e858acf1db63a6feae5c1f89b5cad"
  version "2.3.0"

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
