class TerminalIdea < Formula
  desc "Terminal IDE in the style of IntelliJ IDEA for Java, Kotlin, C, C++, Python, Rust, Go, JavaScript and TypeScript"
  homepage "https://github.com/BooperFlow/terminal-idea"
  url "https://github.com/BooperFlow/terminal-idea/archive/refs/tags/v2.6.1.tar.gz"
  sha256 "4d2d15ad6d76d378c89af53736c7270e5d3ac934ebbf45dfac2c439db3cd9730"
  version "2.6.1"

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
