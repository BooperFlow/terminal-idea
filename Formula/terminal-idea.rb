class TerminalIdea < Formula
  desc "Terminal IDE in the style of IntelliJ IDEA for Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript and assembly"
  homepage "https://github.com/BooperFlow/terminal-idea"
  url "https://github.com/BooperFlow/terminal-idea/archive/refs/tags/v2.18.2.tar.gz"
  sha256 "4cf8156dcd6120f6d356395e143be6962bcb14818adfe1104d7263c8861621fa"
  version "2.18.2"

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
