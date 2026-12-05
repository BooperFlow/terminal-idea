#!/usr/bin/env python3
"""Generate package-manager manifests for a release: Homebrew formula (Formula/terminal-idea.rb), Scoop manifest
(bucket/terminal-idea.json) and winget manifests (packaging/winget/<version>/).

usage: make_manifests.py VERSION SOURCE_TARBALL_SHA256 WINDOWS_ZIP_SHA256 WINDOWS_SETUP_SHA256
"""
import json
import os
import shutil
import sys

REPO = 'BooperFlow/terminal-idea'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESC = 'Terminal IDE in the style of IntelliJ IDEA for Java, Kotlin, C, C++, Python, Rust, Go, JavaScript, TypeScript and assembly'


def main():
    version, src_sha, zip_sha, setup_sha = sys.argv[1:5]
    tag = 'v' + version
    os.makedirs(os.path.join(ROOT, 'Formula'), exist_ok=True)
    with open(os.path.join(ROOT, 'Formula', 'terminal-idea.rb'), 'w', encoding='utf-8') as f:
        f.write('''class TerminalIdea < Formula
  desc "%(desc)s"
  homepage "https://github.com/%(repo)s"
  url "https://github.com/%(repo)s/archive/refs/tags/%(tag)s.tar.gz"
  sha256 "%(sha)s"
  version "%(version)s"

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
''' % {'desc': DESC, 'repo': REPO, 'tag': tag, 'sha': src_sha, 'version': version})
    base = 'https://github.com/%s/releases/download/%s/' % (REPO, tag)
    scoop = {
        'version': version, 'description': DESC, 'homepage': 'https://github.com/' + REPO,
        'license': 'Proprietary',
        'url': base + 'TerminalIDEA-windows-x64.zip', 'hash': zip_sha,
        'bin': [['tidea.exe', 'tidea']], 'shortcuts': [['tidea.exe', 'Terminal IDEA']],
        'suggest': {'JDK': ['java/temurin-lts-jdk']},
        'checkver': {'github': 'https://github.com/' + REPO},
        'autoupdate': {'url': 'https://github.com/%s/releases/download/v$version/TerminalIDEA-windows-x64.zip' % REPO,
                       'hash': {'url': '$baseurl/SHA256SUMS'}},
    }
    os.makedirs(os.path.join(ROOT, 'bucket'), exist_ok=True)
    with open(os.path.join(ROOT, 'bucket', 'terminal-idea.json'), 'w', encoding='utf-8') as f:
        json.dump(scoop, f, indent=4)
        f.write('\n')
    winget = os.path.join(ROOT, 'packaging', 'winget')
    for old in os.listdir(winget) if os.path.isdir(winget) else []:
        if old != version and os.path.isdir(os.path.join(winget, old)):
            shutil.rmtree(os.path.join(winget, old))           # only the last version: the older ones are in the history
    d = os.path.join(winget, version)
    os.makedirs(d, exist_ok=True)
    pid = 'BooperFlow.TerminalIDEA'
    url = 'https://github.com/' + REPO
    head = '# yaml-language-server: $schema=https://aka.ms/winget-manifest.%s.1.28.0.schema.json\n\nPackageIdentifier: ' + pid + '\nPackageVersion: ' + version + '\n'
    tail = 'ManifestType: %s\nManifestVersion: 1.28.0\n'
    files = {
        pid + '.yaml': head % 'version' + 'DefaultLocale: en-US\n' + tail % 'version',
        pid + '.installer.yaml': head % 'installer' + (
            'MinimumOSVersion: 10.0.17763.0\nInstallerType: inno\nScope: user\nUpgradeBehavior: install\nCommands:\n- tidea\nInstallers:\n'
            '- Architecture: x64\n  InstallerUrl: %sTerminalIDEA-Setup-x64.exe\n  InstallerSha256: %s\n') % (base, setup_sha.upper()) + tail % 'installer',
        pid + '.locale.en-US.yaml': head % 'defaultLocale' + (
            'PackageLocale: en-US\nPublisher: BooperFlow\nPublisherUrl: https://github.com/BooperFlow\nPublisherSupportUrl: %s/issues\n'
            'PackageName: Terminal IDEA\nPackageUrl: %s\nLicense: Proprietary\nShortDescription: %s\nTags:\n- ide\n- java\n- python\n- terminal\n- tui\n'
            'ReleaseNotesUrl: %s/releases/tag/%s\n') % (url, url, DESC, url, tag) + tail % 'defaultLocale',
    }
    for name, text in files.items():
        with open(os.path.join(d, name), 'w', encoding='utf-8') as f:
            f.write(text)
    print('manifests for', version)


if __name__ == '__main__':
    main()
