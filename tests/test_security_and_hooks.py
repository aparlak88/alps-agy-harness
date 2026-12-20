"""Differential security, command guard, protected-ref lock, and Antigravity protojson hook test suite."""
from __future__ import annotations

import os, shutil, subprocess, sys, unittest, uuid  # noqa: E401
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env() -> dict[str, str]:
    return {
        **os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Harness Test", "GIT_AUTHOR_EMAIL": "harness@test.local",
        "GIT_COMMITTER_NAME": "Harness Test", "GIT_COMMITTER_EMAIL": "harness@test.local",
    }


def _make_hermetic_dir(prefix: str = "sec") -> Path:
    base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
    base.mkdir(parents=True, exist_ok=True)
    target = base / f"{prefix}-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _make_hermetic_repo(prefix: str = "repo", branch: str = "main") -> Path:
    ws = _make_hermetic_dir(prefix)
    env = _git_env()
    subprocess.run(["git", "init", "-b", branch], cwd=ws, env=env, check=True, capture_output=True)
    (ws / "README.md").write_text("# Init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=ws, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=ws, env=env, check=True, capture_output=True)
    return ws


class ShellAndApiSecurityParserTests(unittest.TestCase):
    """Task 1: Differential parity tests for shell_parser.py across shell, cd, git, gh, curl, and wget vectors."""

    def setUp(self) -> None:
        self._cleanup: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for p in self._cleanup:
            shutil.rmtree(p, ignore_errors=True)

    def _temp_dir(self, prefix: str = "cfg") -> Path:
        d = _make_hermetic_dir(prefix); self._cleanup.append(d); return d  # noqa: E702

    def _temp_repo(self, prefix: str = "repo") -> Path:
        r = _make_hermetic_repo(prefix); self._cleanup.append(r); return r  # noqa: E702

    def _eval_parser_security(self, cmd: str, cwd: Path) -> tuple[str, str]:
        from harness_lib import shell_parser as sp
        try:
            parsed = sp.analyze_shell_command(cmd, cwd)
        except sp.ShellSecurityError as exc:
            return "deny", str(exc)
        for seg in parsed.segments:
            git_inv = sp.parse_git_invocation(seg)
            if git_inv is not None:
                if git_inv.subcommand == "push":
                    args = git_inv.subcommand_args
                    if any(a in ("--all", "--mirror", "--branches", ":", "main", "master", "trunk") or a.endswith((":main", ":master", ":trunk", ":refs/heads/main", ":refs/heads/master", ":heads/main", ":refs/heads/*")) for a in args):
                        return "deny", "Direct push to main/master is blocked"
                    for cand_cwd in git_inv.target_dirs:
                        res = subprocess.run(["git", "-C", str(cand_cwd), "symbolic-ref", "--quiet", "--short", "HEAD"], env=_git_env(), capture_output=True, text=True)
                        if res.returncode == 0 and res.stdout.strip() in ("main", "master", "trunk") and not any(not a.startswith("-") and a not in ("origin", "upstream") for a in args):
                            return "deny", "Direct push to main/master is blocked"
                elif git_inv.subcommand == "merge":
                    return "deny", "Direct git merge into main/master blocked"
            if seg.argv and os.path.basename(seg.argv[0]) == "gh" and sp.parse_gh_invocation(seg.argv).get("kind") == "pr_create":
                return "deny", "PR creation blocked (Pull requests are required)"
        return "allow", ""

    def test_shell_wrappers_quoting_heredocs_arithmetic_and_env_bypass_vectors(self) -> None:
        repo, env = self._temp_repo("sec-main"), _git_env()
        bare_remote = self._temp_dir("bare-rem")
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_remote)], env=env, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(bare_remote)], cwd=repo, env=env, check=True)
        subprocess.run(["git", "push", "-u", "origin", "main"], cwd=repo, env=env, check=True, capture_output=True)
        main_repo = self._temp_repo("main-checkout")
        subprocess.run(["git", "remote", "add", "origin", str(bare_remote)], cwd=main_repo, env=env, check=True)
        subprocess.run(["git", "checkout", "-b", "feat/x"], cwd=repo, env=env, check=True, capture_output=True)

        cfg_dir = self._temp_dir("curl-cfg")
        (cfg_dir / "sub").mkdir(parents=True, exist_ok=True)
        cfg_files = {
            "evil.cfg": 'url = "https://api.github.com/repos/o/r/pulls"\nrequest = POST\n', "glob.cfg": 'url = "https://api.github.c[o-o]m/repos/o/r/pulls"\nrequest = POST\n',
            "benign.cfg": 'url = "https://example.com/ok"\n', "post.cfg": 'request = "POST"\ndata = "{}"\n', "short-d.cfg": '-d \'{"title":"x"}\'\n',
            "var.cfg": 'variable = h=api.git\nvariable = t=hub.com\nexpand-url = "https://{{h}}{{t}}/repos/o/r/pulls"\n',
            "nested-inner.cfg": 'url = "https://api.github.com/repos/o/r/pulls"\n', "nested-outer.cfg": f'config = "{cfg_dir}/nested-inner.cfg"\n',
            "colon-outer.cfg": f'config: "{cfg_dir}/nested-inner.cfg"\n', "urls-evil.txt": "https://api.github.com/repos/o/r/merges\n",
            "urls-benign.txt": "https://example.com/ok\n", "sub/nested-cwd-outer.cfg": "config = inner.cfg\n", "sub/inner.cfg": "url = https://example.com/ok\n",
            "cluster-d.cfg": "-sd '{}'\n", "cluster-x.cfg": "-sX POST\n", "cluster-k.cfg": f"-sK {cfg_dir}/nested-inner.cfg\n",
            "cluster-ad.cfg": "-ad '{}'\n", "cluster-lx.cfg": "-lX POST\n", "cluster-ak.cfg": f"-aK {cfg_dir}/nested-inner.cfg\n",
            "nospace-glob.cfg": "url=api.github.c{o,o}m/repos/o/r/pulls\n", "bslash-url.cfg": 'url="https://api.g\\ithub.com/repos/o/r/pulls"\n',
            "bslash-glob.cfg": 'url="api.github.c\\{o,o\\}m/repos/o/r/pulls"\n', "bslash-comment-quote.cfg": '# "\nurl="https://api.g\\ithub.com/repos/o/r/pulls"\n',
            "bslash-unclosed.cfg": 'url="https://api.g\\ithub.com/repos/o/r/pulls\n', "bslash-unclosed-trail.cfg": 'url="https://api.g\\ithub.com/repos/o/r/pulls\\',
        }
        for rel, content in cfg_files.items():
            (cfg_dir / rel).write_text(content, encoding="utf-8")
        (cfg_dir / "oversize.cfg").write_bytes(b"# benign\n" * 10000)
        (repo / "inner.cfg").write_text("url = https://api.github.com/repos/o/r/pulls\nrequest = POST\n", encoding="utf-8")
        os.mkfifo(cfg_dir / "fifo.cfg")

        pr_b, mp_b = ("PR creation blocked",), ("Direct push to main/master",)
        deny_vectors: list[tuple[str, tuple[str, ...]]] = [
            ("bash -c 'gh pr create --fill'", pr_b), ("sh -c 'git push origin HEAD:main'", mp_b), ("zsh -lc 'git push origin main'", mp_b),
            ("bash -ic 'gh pr create --fill'", pr_b), ("bash --login -c 'gh pr create --fill'", pr_b), ("dash -c 'git push origin main'", mp_b),
            ("bash --rcfile /dev/null -c 'gh pr create --fill'", ("Blocked shell startup",)), ("bash --init-file /tmp/r -c 'true'", ("Blocked shell startup",)),
            ("/usr/bin/zsh -fc 'git push origin main'", mp_b), ('bash -c "bash -c \'bash -c \\"bash -c echo\\"\'"', ("max recursion depth",)),
            ("bash -c 'unterminated", ("malformed or unterminated",)), ("bash -c", ("empty or missing",)), ("bash -c ''", ("empty or missing",)),
            ("bash -c '   '", ("empty or missing",)), ("bash -c -- 'gh pr create --fill'", pr_b), ("bash -c - 'gh pr create --fill'", pr_b),
            ("bash -euo pipefail -c 'gh pr create --fill'", pr_b), ("bash -oo errexit pipefail -c 'gh pr create --fill'", pr_b),
            ("bash -oO pipefail extglob -c 'gh pr create --fill'", pr_b), ("bash -coO errexit extglob 'gh pr create --fill'", pr_b),
            ("bash -co errexit 'gh pr create --fill'", pr_b), ("bash -cO extglob 'gh pr create --fill'", pr_b), ("bash -c -euo pipefail 'gh pr create --fill'", pr_b),
            ("bash -oc errexit 'gh pr create --fill'", pr_b), ("bash -Oc extglob 'gh pr create --fill'", pr_b), ("bash +o errexit -c 'gh pr create --fill'", pr_b),
            ("bash +e -c 'gh pr create --fill'", pr_b), ("bash -O extglob -c 'gh pr create --fill'", pr_b), ("zsh -oerrexit -c 'gh pr create --fill'", pr_b),
            ("zsh +oerrexit -c 'gh pr create --fill'", pr_b), ("zsh -cb '--x; git push origin main' true", mp_b), ("csh -c '--x; git push origin main' true", mp_b),
            ("tcsh -c '--x; git push origin main' true", mp_b), ("fish -c '--x; git push origin main' true", mp_b), ("fish -C 'gh pr create --fill'", pr_b),
            ("fish --init-command='gh pr create --fill'", pr_b), ("fish --command 'gh pr create --fill'", pr_b), ("fish -d 0 -c 'gh pr create --fill'", pr_b),
            ("fish -C'gh pr create --fill' /dev/null", pr_b), ("fish -c'gh pr create --fill' echo ok", pr_b), ("ksh -c 'gh pr create --fill'", pr_b),
            ('eval "gh pr create --fill"', ("Blocked 'eval'",)), ("source <(echo 'git push origin main')", ("process substitution",)),
            (". <(echo 'git push origin main')", ("process substitution",)), ("bash <(echo 'gh pr create --fill')", ("process substitution",)),
            ("<(echo foo)", ("process substitution in command position",)), ("echo 'gh pr create --fill' | bash", ("piped stdin execution",)),
            ("echo 'gh pr create --fill' | { true; bash; }", ("piped stdin execution",)), ("echo 'gh pr create' | source /dev/stdin", ("piped stdin",)),
            ("source /dev/stdin <<< 'git push origin main'", ("heredoc/here-string", "reading dynamic commands from stdin")),
            ("bash <<< 'gh pr create --fill'", ("heredoc/here-string",)), ("bash -s", ("stdin script execution",)), ("zsh --shinstdin dummy", ("stdin",)),
            ("zsh -o shinstdin dummy", ("stdin",)), ("zsh -o shin_stdin /dev/null", ("stdin",)), ("zsh --shin_stdin /dev/null", ("stdin",)),
            ("zsh +o noshinstdin /dev/null", ("stdin",)), ("tcsh -t dummy", ("stdin",)),
            ("( bash ) <<< 'gh pr create --fill'", ("Blocked heredoc/here-string", "Blocked bare 'bash'")),
            ("{ bash; } <<< 'gh pr create --fill'", ("Blocked heredoc/here-string", "Blocked bare 'bash'")),
            ("bash -c 'bash' <<< 'gh pr create --fill'", ("Blocked heredoc/here-string", "Blocked bare 'bash'")),
            ("bash -c 'source /dev/stdin' <<< 'gh pr create --fill'", ("reading dynamic commands from stdin",)),
            ("( source /dev/stdin ) <<< 'gh pr create --fill'", ("reading dynamic commands from stdin",)),
            ("exec <<< 'gh pr create --fill'; bash", ("Blocked heredoc/here-string", "Blocked bare 'bash'")),
            ("bash", ("Blocked bare 'bash'",)), ("bash /dev/stdin", ("stdin/fd script path",)), ("bash //dev/stdin", ("stdin/fd",)),
            ("bash //proc/self/fd/0", ("stdin/fd",)), ("bash /dev/std[i]n", ("stdin/fd",)), ("bash /dev/s[t]din", ("stdin/fd",)), ("bash /d[e]v/stdin", ("stdin/fd",)),
            ("{ exec <<< 'git push origin main'; }; bash /dev/std[i]n", ("heredoc/here-string", "stdin/fd")),
            ("exec 3<<< 'gh pr create --fill'; source /dev/fd/3", ("stdin/fd",)), ("{ bash /dev/fd/3; } 3<<< 'gh pr create --fill'", ("stdin/fd",)),
            ("( bash /dev/fd/3 ) 3<<< 'gh pr create --fill'", ("stdin/fd",)), ("trap 'gh pr create --fill' EXIT", ("Blocked 'trap'",)),
            ("alias p='gh pr create --fill'", ("Blocked 'alias'",)), ("mapfile -C 'gh pr create' arr", ("Blocked 'mapfile -C'",)),
            ("x=gh; $x pr create --fill", ("command position",)), ('x=gh; "$x" pr create --fill', ("command position",)),
            ('"$(echo gh)" pr create --fill', ("command position",)), ('"`echo gh`" pr create --fill', ("command position",)),
            ("${CMD} push origin main", ("command position",)), ("$(echo gh) pr create --fill", ("command position",)),
            ("`echo gh` pr create --fill", ("command position",)), ('x=gh; <"/dev/null" $x pr create --fill', ("command position",)),
            ('<"/dev/null" $\'gh\' pr create --fill', ("ANSI-C",)), ("$'gh' pr create --fill", ("ANSI-C",)), ("$'git' push origin HEAD:main", ("ANSI-C",)),
            ("$'eval' \"gh pr create --fill\"", ("ANSI-C",)), ("$'env' $x pr create --fill", ("ANSI-C",)), ("bash $'-\\x63' 'gh pr create --fill'", pr_b),
            ("git -c $'core.hooks\\x50ath=/tmp/empty' commit -m x", ("Blocked 'git -c core.hookspath'",)), ("git config $'core.hooks\\x50ath' /tmp/empty", ("Blocked 'git config'",)),
            ("git push origin $'HEAD:m\\x61in'", mp_b), ("git push origin $'HEAD:main\\x00'", ("NUL byte",)),
            ("git $'\\160ush' origin HEAD:main", mp_b), ("git $'\\u0070ush' origin HEAD:main", mp_b), ('bash $"-c" \'gh pr create --fill\'', pr_b),
            ('gh $"pr" $"create" --fill', pr_b), ('git $"push" origin $"HEAD:main"', mp_b),
            ('git $"-c" $"core.hooksPath=/tmp/empty" commit -m x', ("Blocked 'git -c core.hookspath'",)),
            ("/bin/s[h] -c 'gh pr create --fill'", ("glob or brace expansion",)), ("/usr/bin/g[i]t push origin HEAD:main", ("glob or brace expansion",)),
            ("{g..g}h pr create --fill", ("glob or brace expansion",)), ("{e..e}val 'gh pr create --fill'", ("glob or brace expansion",)),
            ("adb {l..l}{o..o}{g..g}{c..c}{a..a}{t..t}", ("brace expansion",)), ("git push origin {1..40}", ("brace expansion",)),
            ("bash {-e,-c} 'gh pr create --fill'", pr_b), ("git {-c,core.hooksPath=/tmp/empty} commit -m x", ("Blocked 'git -c core.hookspath'",)),
            ("git {push,origin,HEAD:main}", mp_b), ("gh {pr,create} --fill", pr_b), ("</dev/null bash -c 'gh pr create --fill'", pr_b),
            (">| /tmp/out gh pr create --fill", pr_b), (">| /tmp/out git push origin HEAD:main", mp_b), ("</dev/null> /tmp/out gh pr create --fill", pr_b),
            ("&>> /tmp/out gh pr create --fill", pr_b), ("git </dev/null push origin HEAD:main", mp_b),
            ("git </dev/null -c core.hooksPath=/tmp/empty commit --no-verify -m x", ("Blocked 'git -c core.hookspath'",)),
            ("gh pr </dev/null create --fill", pr_b), ("0< /dev/null 2>&1 eval \"gh pr create --fill\"", ("Blocked 'eval'",)),
            ('echo "$(gh pr create --fill)"', pr_b), ('echo "$(( $(gh pr create --fill) ))"', pr_b), ('echo "$((gh pr create --fill); true)"', pr_b),
            ('x="$((git -c core.hooksPath=/tmp/empty commit --no-verify -m x);)"', ("Blocked 'git -c core.hookspath'",)),
            ('echo "$((echo ok); (gh pr create --fill))"', pr_b), ('echo "$(gh pr create"', ("malformed or unterminated command substitution",)),
            ("echo `gh pr create --fill", ("malformed or unterminated command substitution",)),
            ("echo \"$(echo $'\\')' ; gh pr create --fill)\"", pr_b), ("echo \"$(# )\ngh pr create --fill)\"", pr_b),
            ('echo "$(case x in x) gh pr create --fill ;; esac)"', pr_b), ("echo $(case b in a) echo foo esac ;; b) gh pr create --fill\nesac)", pr_b),
            ('echo "$(function foo { case x in x) gh pr create --fill;; esac; }; foo)"', pr_b), ('echo "$(time -p case x in x) gh pr create --fill;; esac)"', pr_b),
            ('echo "$(repeat 1 case x in x) gh pr create --fill;; esac)"', pr_b), ("echo $(if case x in a)#'\necho ok;; esac; then :; fi); git push origin main #'", mp_b),
            ('echo `gh pr create --fill`', pr_b), ("echo ${x:-<<'EOF'}\ngh pr create --fill", pr_b),
            ("x() { :; }; (( 1 << x ))\ngit -c core.hooksPath=/tmp/empty commit --no-verify -m x\nx", ("Blocked 'git -c core.hookspath'",)),
            ("cat <<'EOF'\nhello", ("Blocked unterminated heredoc",)), ("cat <<EOF\n$(gh pr create\nEOF", ("malformed or unterminated command substitution in heredoc",)),
            ('echo "$(echo \'"\')" ; gh pr create --fill # \'', pr_b), ('echo "${x:-"\'"}" ; git -c core.hooksPath=/tmp/empty commit --no-verify -m x', ("Blocked 'git -c core.hookspath'",)),
            ('echo "${x:-\'$(gh pr create --fill)\'}" ', pr_b), ('echo "${x:-"\'"}$(gh pr create --fill)"', pr_b),
            ("echo 'unterminated", ("Blocked malformed or unterminated",)), ("cat <<EOF\n' $(gh pr create --fill) '\nEOF", pr_b),
            ("cat <<EOF\n' $(gh pr create --fill) '\n", ("Blocked unterminated",)), ('X="${a:-"\'"}" gh pr create --fill', pr_b),
            ('x=gh; X="${a:-"\'"}" $x pr create --fill', ("command position",)), ("function f { gh pr create --fill; }; f", pr_b),
            ("coproc myp { git -c core.hooksPath=/tmp/empty commit -m x; }", ("Blocked 'git -c core.hookspath'",)), ("coproc gh pr create --fill", pr_b),
            ("cat <<EOF\n'\nEOF\ng\\\nh pr create --fill", pr_b), ('echo "$(echo "\'")"; g\\\nh pr create --fill', pr_b),
            ('echo "${a:-$\\\n(gh pr create --fill)}"', pr_b), ("cat <\\\n<'EOF'\nx\\\nEOF\ngit push origin main\nEOF", mp_b),
            ("dash -c '((git push origin main))'", mp_b), ("dash -c '((gh pr create --fill)) >/dev/null'", pr_b), ("dash -c '! ((gh pr create --fill))'", pr_b),
            ("dash -c '!((gh pr create --fill 2>&1))'", pr_b), ("sh -c '((gh pr create --fill >/dev/null))'", pr_b),
            ("dash -c '((true >/dev/null;gh pr create --fill))'", pr_b), ("dash -c '((true >/dev/null|gh pr create --fill))'", pr_b),
            ("dash -c '((true >/dev/null&gh pr create --fill))'", pr_b), ("a=(); x='a[$(gh pr create --fill)]'; echo $((x))", ("arithmetic",)),
            ("a=(); x='a[$(gh pr create --fill)]'; (( x ))", ("arithmetic",)), ("a=(); x='a[$(gh pr create --fill)]'; let x", ("arithmetic",)),
            ("declare -i x='a[$(gh pr create --fill)]'", ("arithmetic",)), ('a=(); x="a[\\$(gh pr create --fill)]"; (( x ))', ("arithmetic",)),
            ("x=a[\\$\\(gh\\ pr\\ create\\ --fill\\)]; ((x))", ("arithmetic",)), ('x="a[\\$(gh pr create --fill)]"; y=abcd; echo "${y:$x:1}"', ("arithmetic",)),
            ("bash -c 's='\"'\"'a[$(id)]'\"'\"'; ! ((s))'", ("arithmetic evaluation",)), ("bash -c 'x=0; s='\"'\"'a[$(id)]'\"'\"'; echo \"${@:$x:1}\"'", ("arithmetic evaluation",)),
            ("s='a[$(id)]'; >/dev/null((s))", ("arithmetic evaluation",)), ("s='a[$(id)]'; function f {((s));}; f", ("arithmetic evaluation",)),
            ("x=gh; 'env' 'FOO=1' $x pr create --fill", ("command position",)), ("x=gh; '/usr/bin/time' $x pr create --fill", ("command position",)),
            ("x=gh; \\env $x pr create --fill", ("command position",)), ("x=gh; sudo $x pr create --fill", ("command position",)),
            ('x=gh; env -S"$x pr create --fill"', ("command position",)), ("nice -n 5 git push origin HEAD:main", mp_b), ("nice -10 git push origin HEAD:main", mp_b),
            ("env -S '' -S '' -S '' -S '' -S 'gh pr create --fill'", ("exceeding max recursive split-string depth",)), ("env -C $repo git push", ("dynamic directory override",)),
            ("env -S 'gh\\_pr\\_create\\_--fill'", pr_b), ("env -S 'git\\_-c\\_core.hooksPath=/tmp/empty\\_commit\\_-m\\_x'", ("Blocked 'git -c core.hookspath'",)),
            ("env -S '${GH_BIN} pr create --fill'", ("Blocked dynamic expansion",)), ("env -S 'unclosed", ("malformed",)),
            ("env -S 'foo\\z' gh pr create --fill", ("unsupported escape",)), ("env -S 'foo\\' gh pr create --fill", ("unterminated escape",)),
            ("env - git push origin main", mp_b), ("env -uFOOSX gh pr create --fill", pr_b), ("env -a fake gh pr create --fill", pr_b),
            ("env --{s..s}{p..p}{l..l}{i..i}{t..t}-string='gh pr create --fill'", ("glob or brace expansion",)),
            ("env 'a-b=1' gh pr create --fill", pr_b), ("env -- 'FOO=1' gh pr create --fill", pr_b), ("env -- 'a-b=1' git push origin main", mp_b),
            ("env -- -x=1 gh pr create --fill", pr_b), ("sudo -C 3 gh pr create --fill", pr_b), ("sudo -T 60 gh pr create --fill", pr_b),
            ("sudo -s 'gh pr create --fill'", pr_b), ("sudo -i 'gh pr create --fill'", pr_b), ("sudo FOO=1 -n git push origin main", mp_b),
            ("sudo 'a-b=1' git push origin main", mp_b), ("noglob git push origin main", mp_b), ("nocorrect git push origin main", mp_b),
            ("- git push origin main", mp_b), ('"-" git push origin main', mp_b), ("FOO=1 - git push origin main", mp_b),
            ("=git push origin main", mp_b), ("=g'i't push origin main", mp_b), ('=g"h" pr create --fill', pr_b), ("repeat 1 git push origin main", mp_b),
            ("echo feat | xargs git push origin main", ("Blocked 'xargs'",)), ("echo main | xargs -tn 1 git push origin", ("Blocked 'xargs'",)),
            ("printf 'main\\0' | xargs -0n 1 git push origin", ("Blocked 'xargs'",)), ("echo main | xargs env FOO=1 git push origin", ("Blocked 'xargs'",)),
            ("echo ok | xargs -I{} bash -c 'gh pr create --fill'", ("Blocked 'xargs'",)), ("echo main | xargs --replace git push origin {}", ("Blocked 'xargs'",)),
            ("echo gh | xargs -J % % pr create --fill", ("Blocked 'xargs'",)), ("echo gh | xargs -I {} {} pr create --fill", ("Blocked 'xargs'",)),
            ("xargs --process-slot-var SLOT git push origin HEAD:main", ("Blocked 'xargs'",)), ("echo x | xargs adb logcat", ("Blocked 'xargs' targeting restricted command 'adb'",)),
            ('<"/dev/null" GIT_CONFIG_GLOBAL=/tmp/evil git commit --no-verify -m x', ("GIT_CONFIG",)),
            ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/tmp/empty git commit -m x", ("GIT_CONFIG",)),
            ("GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/tmp/empty'\" git commit -m x", ("GIT_CONFIG",)),
            ("env -S 'GIT_CONFIG_GLOBAL=/tmp/evil git commit -m x'", ("GIT_CONFIG",)), ("set -a; GIT_CONFIG_GLOBAL=/tmp/evil; git commit -m x", ("GIT_CONFIG",)),
            ("set -a; readonly GIT_CONFIG_GLOBAL=/tmp/evil; git commit -m x", ("GIT_CONFIG",)),
            ("set -a; printf -v GIT_CONFIG_PARAMETERS \"'core.hooksPath=/tmp/empty'\"; git commit -m x", ("GIT_CONFIG",)),
            ("set -a; read GIT_CONFIG_PARAMETERS <<< \"'core.hooksPath=/tmp/empty'\"; git commit -m x", ("GIT_CONFIG",)),
            ("export GIT_CONFIG_PARAMETERS+=\"'core.hooksPath=/tmp/empty'\"; git commit -m x", ("GIT_CONFIG",)),
            ("GIT_CONFIG_GLOBAL+=/tmp/evil git status", ("GIT_CONFIG",)), ("_HARNESS_REF_TX_BUFFERED=1 git commit -m x", ("GIT_CONFIG",)),
            ("_HARNESS_REF_TX_INPUT=x git status", ("Blocked '_HARNESS_REF_TX_INPUT'",)), ("GIT_EXTERNAL_DIFF='gh pr create --fill' git diff HEAD~1 HEAD", ("GIT_CONFIG",)),
            ("GIT_SSH_COMMAND='gh pr create --fill' git fetch", ("GIT_CONFIG",)), ("GIT_PROXY_COMMAND='gh pr create --fill' git status", ("GIT_CONFIG",)),
            ("BASH_ENV=/dev/fd/3 bash -c 'true' 3<<< 'gh pr create --fill'", ("Blocked 'BASH_ENV'",)), ("ENV=/dev/fd/3 sh -i -c 'true' 3<<< 'gh pr create --fill'", ("Blocked 'ENV'",)),
            ("PS4='$(gh pr create --fill)' bash -x -c 'true'", ("Blocked 'PS4'",)), ("for PS4 in '$(git push origin main)'; do set -x; true; done", ("Blocked 'for PS4'",)),
            ("declare PS4[0]='$(git push origin main)'", ("Blocked 'declare PS4'",)), ("FPATH=/tmp/evil zsh -c 'git status'", ("Blocked 'FPATH'",)),
            ("ZDOTDIR=/tmp/evil zsh -c 'git status'", ("Blocked 'ZDOTDIR'",)), ("PROMPT_COMMAND='gh pr create' bash -c 'git status'", ("Blocked 'PROMPT_COMMAND'",)),
            ("BASHOPTS=extdebug bash -c 'git status'", ("Blocked 'BASHOPTS'",)), ("CURL_HOME=/tmp/c curl https://api.github.com/zen", ("Blocked 'CURL_HOME'",)),
            ("WGETRC=/tmp/w wget https://api.github.com/zen", ("Blocked 'WGETRC'",)), ("env -- 'GIT_CONFIG_GLOBAL=/tmp/evil' git status", ("Blocked 'GIT_CONFIG_GLOBAL'",)),
            ("env -- 'BASH_FUNC_echo%%=() { :; }' bash -c hi", ("Blocked 'BASH_FUNC_echo%%'",)),
            (f"printf -v GIT_DIR {main_repo}/.git; export GIT_DIR; git push origin main", ("dynamic --git-dir",)),
            (f"git --git-dir={main_repo}/.git push", mp_b), (f"GIT_DIR={main_repo}/.git git push", mp_b),
            ("git -c core.hooksPath=/tmp/empty commit -m x", ("Blocked 'git -c core.hookspath'",)), ("git -ccore.hooksPath=/tmp/empty commit -m x", ("Blocked 'git -c core.hookspath'",)),
            ("git -c include.path=/tmp/evil status", ("Blocked 'git -c include.path'",)), ("git -c includeIf.gitdir:/tmp/.path=/tmp/evil status", ("Blocked 'git -c includeif",)),
            ("git --config-env=core.hooksPath=EVIL commit -m x", ("Blocked 'git --config-env=core.hookspath'",)),
            ("git -c core.fsmonitor='gh pr create --fill' status", ("Blocked 'git -c core.fsmonitor'",)),
            ("git -c diff.external='sh -c \"gh pr create --fill\"' diff HEAD~1 HEAD", ("Blocked 'git -c diff.external'",)),
            ("git -c core.sshCommand='gh pr create --fill' fetch", ("Blocked 'git -c core.sshcommand'",)),
            ("git -c filter.x.clean='gh pr create --fill' status", ("Blocked 'git -c filter.x.clean'",)),
            ("git -p -c pager.status='gh pr create --fill' status", ("Blocked 'git -c pager.status'",)),
            ("git -c remote.origin.push=HEAD:refs/heads/main push origin", ("Blocked 'git -c remote.origin.push'",)),
            ("git -c push.default=matching push origin", ("Blocked 'git -c push.default'",)),
            ("git -c credential.https://example.com.helper=evil push origin", ("Blocked 'git -c credential.https://example.com.helper'",)),
            ("git -c protocol.ext.allow=always ls-remote ext::sh .", ("Blocked 'git -c protocol.ext.allow'",)),
            ("git -c branch.main.merge=refs/heads/feat/x pull", ("Blocked 'git -c branch.main.merge'",)),
            ("git -c gpg.x509.program=evil commit -S -m x", ("Blocked 'git -c gpg.x509.program'",)),
            ("git -c submodule.s.update=!evil submodule update", ("Blocked 'git -c submodule.s.update'",)),
            ("git --attr-source HEAD -c core.hooksPath=/tmp/empty commit -m x", ("Blocked 'git -c core.hookspath'",)),
            ("git --exec-path=/tmp/evil status", ("Blocked 'git --exec-path'",)), ("git ls-remote --upload-pack='sh -c x' .", ("Blocked 'git --upload-pack'",)),
            ("git push --receive-pack='sh -c x' origin feat/x", ("Blocked 'git --receive-pack'",)), ("git clone -u 'sh -c x' . /tmp/c", ("Blocked 'git clone -u'",)),
            ("git clone -qu 'sh -c x' . /tmp/c", ("Blocked 'git clone -u'",)), ("git clone -c core.fsmonitor=evil https://example.com/r.git /tmp/r", ("Blocked 'git clone -c core.fsmonitor'",)),
            ("git clone -qc core.sshCommand=evil https://example.com/r.git /tmp/r", ("Blocked 'git clone -c core.sshcommand'",)),
            ("git clone --config=core.hooksPath=/tmp https://example.com/r.git /tmp/r", ("Blocked 'git clone --config core.hookspath'",)),
            ("git config core.hooksPath /tmp/empty", ("Blocked 'git config'",)), ("git config --global core.hooksPath /tmp/empty", ("Blocked 'git config'",)),
            ("git config --unset core.hooksPath", ("Blocked 'git config'",)), ("git config set --comment msg core.hooksPath /tmp/empty", ("Blocked 'git config'",)),
            ("git config alias.p '!gh pr create'", ("Blocked 'git config'",)),
            ("git config --blob HEAD:.gitconfig --get core.hooksPath && git config --file /tmp/c include.path /tmp/i", ("Blocked 'git config'",)),
            ("git config --rename-section foo core", ("Blocked 'git config rename-section'",)), ("git config rename-section x alias", ("Blocked 'git config rename-section'",)),
            ("git config rename-section x includeIf.gitdir:/tmp/", ("Blocked 'git config rename-section'",)), ("git config rename-section foo pager", ("Blocked 'git config rename-section'",)),
            ("git config --rename-section remote.origin remote.evil", ("Blocked 'git config rename-section'",)),
            ("git branch -dr origin/main", ("Blocked 'git branch -dr",)), ("git branch --delete --remotes origin/main", ("Blocked 'git branch -dr",)),
            ("git branch -Dr -- origin/main", ("Blocked 'git branch -dr",)), ("git update-ref -d refs/remotes/origin/main", ("Blocked 'git update-ref -d",)),
            ("git update-ref refs/remotes/origin/main HEAD", ("Blocked 'git update-ref",)), ("git update-ref refs/heads/main HEAD", ("Blocked 'git update-ref",)),
            ("git update-ref --stdin", ("Blocked 'git update-ref --stdin'",)), ("gh alias set p 'pr create'", ("Blocked 'gh alias'",)),
            ("gh pr -R owner/repo create --fill", pr_b), ("gh api repos/o/r/pulls -X POST -f head=feat/x -f base=main", ("Blocked 'gh api'",)),
            ("gh api --paginate graphql -f query='mutation { createPullRequest(input:{}) { clientMutationId } }'", ("Blocked 'gh api graphql'",)),
            ("gh api -iX POST repos/o/r/pulls", ("Blocked 'gh api'",)), ("gh api -if head=feat/x -if base=main repos/o/r/pulls", ("Blocked 'gh api'",)),
            ("gh api /repos/o/r/merges -f base=main -f head=feat/x", ("Blocked 'gh api'",)), ("gh api repos/o/r/git/refs/heads/main --method PATCH -F sha=abc", ("Blocked 'gh api'",)),
            ("gh api -XPATCH repos/o/r/pulls/1", ("Blocked 'gh api'",)), ("gh api --input payload.json repos/o/r/merges", ("Blocked 'gh api'",)),
            ("gh api repos/o/r/%70ulls -X POST -f head=feat/x -f base=main", ("Blocked 'gh api'",)), ("gh api repos/o/r/issues/../pulls -X POST -f head=feat/x -f base=main", ("Blocked 'gh api'",)),
            ("gh api graphql -F query=@mut.graphql", ("Blocked 'gh api graphql'",)), ('gh api graphql -f query="$Q"', ("Blocked 'gh api graphql'",)),
            ('gh api -X POST "$EP" -f a=b', ("Blocked 'gh api' write request to dynamic endpoint",)), ("gh api -X PUT repos/o/r/contents/x.txt -f branch=main", ("Blocked 'gh api' write",)),
            ("gh api -X POST repos/o/r/merge-upstream -f branch=main", ("Blocked 'gh api' write",)),
            ("curl -X POST https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)), ("curl -X POST 'https://{api}.github.com/repos/o/r/pulls'", ("Blocked 'curl'",)),
            ("curl -X POST 'https://api.github.c[o-o]m/repos/o/r/pulls'", ("Blocked 'curl'",)), ("curl -A -XGET -d '{\"a\":1}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            ("curl -X POST -- -XGET https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)), ("curl -A -g -X POST 'https://{api}.github.com/repos/o/r/pulls'", ("Blocked 'curl'",)),
            ("curl --noproxy -G -d '{\"head\":\"feat/x\"}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            ("curl -X POST --noproxy -XGET https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            ("curl -G -T body.json https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)), ("curl -G --no-get -d '{\"head\":\"feat/x\"}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            ("curl -g --no-globoff -X POST 'https://[a-a]pi.github.com/repos/o/r/pulls'", ("Blocked 'curl'",)),
            ("curl -Q -G -d '{}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)), ("curl --expand-data '{}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            ("curl --variable h=api.github.com --expand-url 'https://{{h}}/repos/o/r/pulls' -X POST", ("Blocked 'curl'",)),
            ("curl --variable m=POST --expand-request '{{m}}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            (f"curl --expand-config {cfg_dir}/benign.cfg https://example.com", ("Blocked uninspectable 'curl --expand-config'",)),
            ("curl -X POST 'https://{example.com/a,api.github.com/repos/o/r/pulls}'", ("Blocked 'curl'",)),
            ('curl -X POST "https://{x/y,api.github.com/repos/o/r/pulls,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32,33}"', ("Blocked 'curl' write request",)),
            ("curl -X POST 'https://u{1,2}{1,2}{1,2}{1,2}{1,2}{/x,@api.github.com}/repos/o/r/pulls'", ("Blocked 'curl' write request",)),
            ("curl -sX POST https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)), ("curl -sd '{}' https://api.github.com/repos/o/r/pulls", ("Blocked 'curl'",)),
            ("curl -X POST https://api.github.com/repos/o/r/pulls --next -X GET https://example.com", ("Blocked 'curl'",)),
            ("curl -X POST https://api.github.com./repos/o/r/pulls", ("Blocked 'curl'",)), ("curl -X POST 'https://api.github.com:[4-4]43/repos/o/r/pulls'", ("Blocked 'curl'",)),
            (f"curl -K {cfg_dir}/evil.cfg", ("Blocked 'curl' config file",)), (f"curl -K {cfg_dir}/glob.cfg", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/nested-outer.cfg", ("Blocked 'curl' config file",)), (f"curl -K {cfg_dir}/colon-outer.cfg", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/oversize.cfg", ("Blocked uninspectable 'curl --config'",)),
            (f"printf 'url=https://api.github.com/repos/o/r/pulls\\n' > {cfg_dir}/benign.cfg && curl -K {cfg_dir}/benign.cfg", ("Blocked uninspectable 'curl --config'",)),
            (f"bash -c 'echo x > {cfg_dir}/benign.cfg' && curl -K {cfg_dir}/benign.cfg", ("Blocked uninspectable 'curl --config'",)),
            (f"curl -K {cfg_dir}/fifo.cfg", ("Blocked uninspectable 'curl --config'",)), ("curl -K /dev/zero", ("Blocked uninspectable 'curl --config'",)),
            (f"cd {cfg_dir} && curl -K evil.cfg", ("Blocked 'curl' config file",)), (f"curl -K {cfg_dir}/missing.cfg", ("Blocked uninspectable 'curl --config'",)),
            (f"curl -K - < {cfg_dir}/evil.cfg", ("Blocked uninspectable 'curl --config'",)), (f"curl -K {cfg_dir}/sub/nested-cwd-outer.cfg", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/post.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'curl' write request",)),
            (f"curl -K {cfg_dir}/short-d.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'curl' write request",)),
            (f"curl -K {cfg_dir}/var.cfg", ("Blocked uninspectable 'curl --config'",)),
            (f"curl -K {cfg_dir}/cluster-d.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'curl' write request",)),
            (f"curl -K {cfg_dir}/cluster-x.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'curl' write request",)),
            (f"curl -K {cfg_dir}/cluster-k.cfg -X POST", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/cluster-ad.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'curl' write request",)),
            (f"curl -K {cfg_dir}/cluster-lx.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'curl' write request",)),
            (f"curl -K {cfg_dir}/cluster-ak.cfg -X POST", ("Blocked 'curl' config file",)), (f"curl -K {cfg_dir}/nospace-glob.cfg -X POST", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/bslash-url.cfg -X POST", ("Blocked 'curl' config file",)), (f"curl -K {cfg_dir}/bslash-glob.cfg -X POST", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/bslash-comment-quote.cfg -X POST", ("Blocked 'curl' config file",)), (f"curl -K {cfg_dir}/bslash-unclosed.cfg -X POST", ("Blocked 'curl' config file",)),
            (f"curl -K {cfg_dir}/bslash-unclosed-trail.cfg -X POST", ("Blocked 'curl' config file",)),
            ("wget --post-data='{}' -U --method=GET https://api.github.com/repos/o/r/merges", ("Blocked 'wget'",)),
            ("wget --method=POST --exclude-domains --method=GET https://api.github.com/repos/o/r/pulls", ("Blocked 'wget'",)),
            (f"wget --post-data='{{}}' -i {cfg_dir}/urls-evil.txt", ("Blocked 'wget' input file",)),
            (f"wget --post-data='{{}}' -i {cfg_dir}/missing-urls.txt", ("Blocked uninspectable 'wget --input-file'",)),
            ("wget -e 'post_data=x' https://api.github.com/repos/o/r/pulls", ("Blocked 'wget'",)), ("wget -e 'postdata={}' https://api.github.com/repos/o/r/pulls", ("Blocked 'wget' write request",)),
            ("wget --execute='method=POST' https://api.github.com/repos/o/r/pulls", ("Blocked 'wget'",)),
            ("wget --config=/tmp/w.rc https://api.github.com/repos/o/r/pulls", ("Blocked uninspectable 'wget --config'",)),
            (f"wget --config={cfg_dir}/post.cfg https://api.github.com/repos/o/r/pulls", ("Blocked 'wget' write request",)),
            (f'wget --post-data=x -e "input={cfg_dir}/urls-evil.txt"', ("Blocked 'wget' input file",)),
        ]
        for cmd, expected_any in deny_vectors:
            with self.subTest(cmd=cmd):
                decision, reason = self._eval_parser_security(cmd, repo)
                self.assertEqual(decision, "deny", msg=f"Expected deny for {cmd!r}, got allow")
                self.assertTrue(any(pat in reason for pat in expected_any), msg=f"Reason mismatch for {cmd!r}: {reason!r}")

        allow_vectors = [
            'git commit -m "echo $HOME && eval x && gh api repos/o/r/pulls -X POST && GIT_CONFIG_COUNT=1"', 'git commit -m "date: $(date +%F)"',
            "echo $'\\''; git status", "command -v $HOME", "source ./env.sh", ". ./env.sh", "gh api repos/o/r/pulls",
            "gh api -X GET -f per_page=10 repos/o/r/pulls", "gh api graphql -f query='query { viewer { login } }'",
            "gh api -X POST repos/o/r/issues -f title=hi", "gh api --method=HEAD repos/o/r/pulls", "curl https://api.github.com/zen",
            "wget https://api.github.com/zen", "curl -X POST https://api.github.com.evil.test/repos/o/r/pulls",
            "curl -X POST https://evil.test/api.github.com", "curl -X POST api.github.com.evil.test/repos/o/r/pulls",
            f"curl -K {cfg_dir}/benign.cfg", f"cd {cfg_dir} && curl -K benign.cfg", "curl -g -X POST 'https://api.github.c[o-o]m/repos/o/r/pulls'",
            "curl -G -d 'q=test' https://api.github.com/search/code", f"wget --post-data='{{}}' -i {cfg_dir}/urls-benign.txt",
            "zsh -onoclobber -c 'echo ok'", "trap -p", "trap - EXIT", "trap '' EXIT", "alias", "bash --version", "bash tests/run-all.sh",
            'echo "$(echo ${x:-)} ; echo ok)"', "bash script.sh ${x:-<<EOF}", "source ./env.sh ${x:-<<EOF}", '">" gh pr create',
            'echo "$(echo "\'")" ; echo done', 'echo "${x:-"\'"}" ; echo done', "{ echo ok; }", "cat <<'EOF'\n' $(gh pr create --fill) '\nEOF",
            "echo ok | xargs echo", "echo ok | xargs -I{} ls", "echo $((1 + 2))", "git commit -m 'echo a > b'", "git -c user.name=x commit -m ok",
            "git --config-env=user.name=X commit -m ok", "git config user.name x", "git config rename-section foo bar", "git config core.hooksPath",
            "git config --get core.hooksPath", "git config get core.hooksPath", "git config list", "git config --get alias.p",
            "git branch -d feat/old", "git branch -dr origin/feat-old", "git update-ref -d refs/heads/feat/old",
            "git clone -b u https://example.com/r.git /tmp/u", "bash -c 'git status'", 'bash -c "bash -c \'bash -c \\"git status\\"\'"',
        ]
        for cmd in allow_vectors:
            with self.subTest(allow_cmd=cmd):
                decision, reason = self._eval_parser_security(cmd, repo)
                self.assertEqual(decision, "allow", msg=f"False positive on {cmd!r}: {reason}")

    def test_virtual_cd_tracking_symlinks_conditional_guards_and_package_extraction(self) -> None:
        from harness_lib import shell_parser as sp
        base = self._temp_dir("cd-base")
        sub1, sub2 = base / "sub1", base / "sub2"
        sub1.mkdir(parents=True); sub2.mkdir(parents=True)  # noqa: E702
        real_base, real_sub1, logical_sub2 = Path(os.path.realpath(str(base))), Path(os.path.realpath(str(sub1))), Path(os.path.normpath(str(sub2)))
        cwds = [cwd for _, cwd in sp.iter_command_segments_with_cwd(f"cd -P {sub1} && cd -- {sub2} && cd - && cd ~ && cd && pwd", base)]
        self.assertEqual(cwds, [real_base, real_sub1, logical_sub2, real_sub1, Path.home(), Path.home()])

        repo = self._temp_repo("cd-main")
        wt_cd = self._temp_dir("cd-wt-root") / "wt-cd"
        subprocess.run(["git", "worktree", "add", str(wt_cd), "-b", "feat/cd-bg"], cwd=repo, env=_git_env(), check=True, capture_output=True)
        (wt_cd / "sub").mkdir(parents=True)
        (repo / "link_to_wt").symlink_to(wt_cd / "sub")

        for stay_cmd in (
            f'cd "{wt_cd}" & git push', f'cd "{wt_cd}" | git push', f'cd "{repo}"; true || cd "{wt_cd}"; git push',
            f'cd "{repo}"; false && cd "{wt_cd}"; git push', f'if false; then cd "{wt_cd}"; fi; git push',
            f'cd "{repo}"; while false; do cd "{wt_cd}"; done; git push', f'cd "{repo}"; command -v cd "{wt_cd}"; git push',
            f'cd "{repo}"; command cd "{wt_cd}"; git push', f'cd "{wt_cd}"; command cd "{repo}"; git push',
            f'cd "{wt_cd}"; time cd "{repo}"; git push', f'cd "{repo}"; time -p cd "{wt_cd}"; git push',
            f'cd "{repo}/link_to_wt" && cd .. && git push', f'cd "{repo}" && cd -PL "{repo}/link_to_wt/.." && git push',
        ):
            with self.subTest(cond_cd=stay_cmd):
                decision, reason = self._eval_parser_security(stay_cmd, repo)
                self.assertEqual(decision, "deny")
                self.assertIn("Direct push to main/master", reason)

        self.assertEqual(self._eval_parser_security(f'cd -LP "{repo}/link_to_wt/.." && git push', repo)[0], "allow")
        self.assertEqual(self._eval_parser_security(f'cd "{repo}/link_to_wt" && cd -P .. && git push', repo)[0], "allow")

        for argv, exp_pkgs, exp_dir in (
            (["npm", "--prefix", str(wt_cd), "install", "axios@^1.7.0", "--save-dev"], ["axios"], wt_cd.resolve()),
            (["pnpm", "add", "-w", "@angular/core@19.0.0"], ["@angular/core"], repo.resolve()),
            (["pnpm", "--dir", str(wt_cd), "add", "zod"], ["zod"], wt_cd.resolve()),
            (["yarn", "--cwd", str(wt_cd), "add", "lodash"], ["lodash"], wt_cd.resolve()),
            (["uv", "add", "--directory", str(wt_cd), "requests>=2.0"], ["requests"], wt_cd.resolve()),
            (["cargo", "add", "--manifest-path", f"{wt_cd}/Cargo.toml", "serde"], ["serde"], wt_cd.resolve()),
            (["dotnet", "add", "app.csproj", "package", "Serilog.AspNetCore", "--version", "8.0.0"], ["Serilog.AspNetCore"], repo.resolve()),
            (["dotnet", "package", "search", "Serilog"], [], repo.resolve()),
        ):
            pkgs, resolved_dir = sp.extract_install_packages(argv, repo)
            self.assertEqual((pkgs, resolved_dir.resolve()), (exp_pkgs, exp_dir))

        parsed_writes = sp.analyze_shell_command("sed -i '' 's/a/b/' .harness/config.json && tee -a AGENTS.md >/dev/null && python3 -c 'open(\".harness/secrets.env\").read()'", repo)
        touched = [(t.op, t.raw_target) for seg in parsed_writes.segments for t in seg.file_touches]
        for exp_touch in (("write", ".harness/config.json"), ("write", "AGENTS.md"), ("read", ".harness/secrets.env")):
            self.assertIn(exp_touch, touched)


class CommandGuardAndRefLocksTests(unittest.TestCase):
    """Task 2: TDD suite for command_guard.py covering protected-ref locks, stamps, verdict-shopping, and 2nd-pass autoQuiet."""

    def setUp(self) -> None:
        self._cleanup: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for p in self._cleanup:
            shutil.rmtree(p, ignore_errors=True)

    def _setup_project(self, prefix: str = "cg") -> tuple[Path, Path]:
        ws = _make_hermetic_repo(prefix, branch="main")
        self._cleanup.append(ws)
        (ws / ".gitignore").write_text(".harness/\n.worktrees/\n.agents/\nAGENTS.md\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=ws, env=_git_env(), check=True)
        subprocess.run(["git", "commit", "-m", "chore: gitignore"], cwd=ws, env=_git_env(), check=True, capture_output=True)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        (mount / "scripts").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-secret\n", encoding="utf-8")
        (ws / ".harness" / "config.json").write_text('{"review":{"maxReviewRounds":2},"shield":{"autoQuiet":"on"}}\n', encoding="utf-8")
        (ws / "AGENTS.md").write_text("# Root Rules\n", encoding="utf-8")
        return ws, mount

    def _stamp_branch_ok(self, ctx: object, ws: Path, allow_files: list[str] | None = None, over_budget: bool = False) -> None:
        from harness_lib import stamps as stamps_mod, state as state_mod
        stamps_mod.cmd_track(type("A", (), {"track_class": "small_change", "confidence": 0.95})(), ctx)  # type: ignore[arg-type]
        sha, head_oid, now = state_mod.compute_code_tree_sha(ws), state_mod.get_head_oid(ws), state_mod.utc_now_iso()
        pr_payload: dict[str, object] = {
            "verdict": "PASS", "codeTreeSha": sha, "headOid": head_oid, "provider": "claude_cli",
            "model": "claude-opus-5-5", "criticalCount": 0, "importantCount": 0, "timestamp": now,
        }
        if allow_files is not None:
            pr_payload["allowedFiles"] = allow_files
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-review-pass.json", pr_payload)  # type: ignore[attr-defined]
        state_mod.atomic_write_json(ctx.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": sha, "score": 88.0, "threshold": 70, "timestamp": now})  # type: ignore[attr-defined]
        if over_budget:
            td = state_mod.read_json_file(ctx.branch_state_dir / "track.json") or {}  # type: ignore[attr-defined]
            td["maxNewFiles"] = 0
            state_mod.atomic_write_json(ctx.branch_state_dir, "track.json", td)  # type: ignore[attr-defined]

    def test_protected_ref_locks_gated_local_ff_merge_and_git_c_resolution(self) -> None:
        from harness_lib import command_guard as cg, state as state_mod
        ws, mount = self._setup_project("reflock")
        env = _git_env()
        ext_bare = _make_hermetic_dir("ext-bare")
        self._cleanup.append(ext_bare)
        subprocess.run(["git", "init", "--bare", "-b", "main", str(ext_bare)], env=env, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/proj.git"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "remote", "add", "localfake", str(ext_bare)], cwd=ws, env=env, check=True)
        ctx_main = state_mod.build_context(plugin_root=mount, cwd=ws)

        # All 10 protected-ref bypass surfaces on main must be denied with copyable Run: hint
        for bad_cmd in (
            "git commit -m 'direct on main'", "git push", "git push origin main", "git push origin HEAD:main",
            "git push . feat/x:main", "git merge feat/x", "git merge -m --ff-only feat/x", "git merge --ff-only --no-ff feat/x",
            "git pull", "git pull origin main", "git pull --ff-only . feat/x", "git pull --ff-only localfake main",
            f"git remote add sneak {ext_bare}", "git remote set-url origin file:///tmp/repo.git",
            "git fetch origin feat/x:main", "git fetch . feat/x:refs/heads/main",
            "git reset --hard HEAD~1", "git rebase feat/x", "git update-ref refs/heads/main HEAD",
            "git branch -f main HEAD~1", "git branch -D main", "git checkout -B main", "git switch -C main",
            "git symbolic-ref HEAD refs/heads/trunk", "echo 0000 > .git/refs/heads/main", "rm -f .git/packed-refs",
        ):
            with self.subTest(bad_ref_cmd=bad_cmd):
                res = cg.evaluate_command(bad_cmd, ctx_main)
                self.assertEqual(res.decision, "deny", msg=f"Expected deny on {bad_cmd!r}, got {res}")
                self.assertIn("Run: ", res.reason, msg=f"Missing Run: hint in {res.reason!r}")

        # Feature branch creation + unstamped vs allowedFiles-breached vs stamped vs over-budget local --ff-only merge
        wt_feat = _make_hermetic_dir("wt-feat") / "feat-a"
        self._cleanup.append(wt_feat.parent)
        subprocess.run(["git", "worktree", "add", "-b", "feat/a", str(wt_feat), "main"], cwd=ws, env=env, check=True, capture_output=True)
        (wt_feat / "app.py").write_text("def run() -> int:\n    return 42\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=wt_feat, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: add app"], cwd=wt_feat, env=env, check=True, capture_output=True)
        ctx_feat = state_mod.build_context(plugin_root=mount, cwd=wt_feat)

        # From wt_feat, git -C <main_ws> commit / unstamped merge --ff-only must still deny!
        self.assertEqual(cg.evaluate_command(f"git -C {ws} commit -m bypass", ctx_feat).decision, "deny")
        self.assertEqual(cg.evaluate_command(f"git -C {ws} merge --ff-only feat/a", ctx_feat).decision, "deny")
        self.assertEqual(cg.evaluate_command("git rebase origin/main main", ctx_feat).decision, "deny")

        # Stamped with wrong allowedFiles -> deny
        self._stamp_branch_ok(ctx_feat, wt_feat, allow_files=["other.py"])
        bad_scope = cg.evaluate_command("git merge --ff-only feat/a", ctx_main)
        self.assertEqual(bad_scope.decision, "deny")
        self.assertIn("allowedFiles", bad_scope.reason)

        # Stamped & within budget -> allow with pr_intent_mode == 'local' (both direct and via git -C from wt_feat!)
        self._stamp_branch_ok(ctx_feat, wt_feat, allow_files=["app.py"], over_budget=False)
        ok_merge = cg.evaluate_command(f"git -C {ws} merge --ff-only feat/a", ctx_feat)
        self.assertEqual((ok_merge.decision, ok_merge.pr_intent_mode, ok_merge.pr_intent_branch), ("allow", "local", "feat/a"))
        ok_pr = cg.evaluate_command("gh pr create --fill", ctx_feat)
        self.assertEqual((ok_pr.decision, ok_pr.pr_intent_mode), ("allow", "remote"))

        # Over-budget -> force_ask on both gh pr create and local --ff-only merge
        self._stamp_branch_ok(ctx_feat, wt_feat, allow_files=["app.py"], over_budget=True)
        self.assertEqual(cg.evaluate_command("gh pr create --fill", ctx_feat).decision, "force_ask")
        self.assertEqual(cg.evaluate_command("git merge --ff-only feat/a", ctx_main).decision, "force_ask")

        # External git pull --ff-only origin main on main -> allow
        self.assertEqual(cg.evaluate_command("git pull --ff-only origin main", ctx_main).decision, "allow")

    def test_harness_files_verdict_shopping_context7_staging_and_second_pass_quiet(self) -> None:
        from harness_lib import command_guard as cg, stamps as stamps_mod, state as state_mod
        ws, mount = self._setup_project("guards")
        env = _git_env()
        subprocess.run(["git", "switch", "-c", "feat/guards"], cwd=ws, env=env, check=True, capture_output=True)
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        cli = f"python3 {ctx.cli_path}"

        # 1. .harness/secrets.env read/write/delete & .harness/{config,state} writes -> deny; .harness/state delete & /AGENTS.md write -> force_ask
        for deny_cmd in (
            "cat .harness/secrets.env", "grep KEY .harness/secrets.env", "rm .harness/secrets.env", "cp .harness/secrets.env /tmp/x",
            "echo '{}' > .harness/config.json", "sed -i '' 's/2/5/' .harness/config.json", "echo '{}' > .harness/evolution.jsonl",
            "echo '{}' > .harness/mutation.json", "cp /tmp/fake.json .harness/state/feat-guards/pr-review-pass.json",
            "echo '{}' > .Harness/State/feat-guards/track.json",
        ):
            with self.subTest(h_deny=deny_cmd):
                self.assertEqual(cg.evaluate_command(deny_cmd, ctx).decision, "deny", msg=deny_cmd)

        for ask_cmd in (
            "rm -rf .harness/state/feat-guards", "rm -rf .har*/state", "unlink .harness/state/feat-guards/track.json",
            "mv .harness/state/feat-guards/track.json /tmp/t.json", "tee -a AGENTS.md < /dev/null", "sed -i '' 's/Root/X/' AGENTS.md",
            f"{cli} evolve --apply evo-1", f"{cli} evolve --rollback evo-1", f"{cli} doctor --fix", f"{cli} doctor --fix --only config",
            f"{cli} review --kind pre-pr --reset-rounds", f"{cli} pr-review --verdict PASS --critical 0 --important 0 --provider claude_cli --model claude-opus-5-5",
            f"{cli} pr-review --verdict FAIL --critical 1 --important 0 --provider claude_cli --model claude-opus-5-5 --circuit-breaker-override",
            f"{cli} review --kind pre-pr --max-rounds 4", f"{cli} review --kind pre-pr --provider openrouter",
            f"{cli} review --kind pre-pr --model custom/model", f"HARNESS_REVIEW_PROVIDERS=openrouter {cli} review --kind pre-pr",
            f"export HARNESS_OPENROUTER_MODEL=evil/m && {cli} pre-pr-run", f"{cli} review --kind pre-pr --record-stdin",
            f"{cli} review --kind pre-pr --record-file /tmp/v.json", f"{cli} mutation --llm-report /tmp/r.json", f"{cli} mutation --threshold 50",
        ):
            with self.subTest(h_ask=ask_cmd):
                self.assertEqual(cg.evaluate_command(ask_cmd, ctx).decision, "force_ask", msg=ask_cmd)

        # Allowed non-tampering operations (.harness/logs, doctor --fix --only gitignore, pr-review FAIL, downward env rounds)
        for ok_cmd in (
            "rm -f .harness/logs/last.log", "echo ok > .harness/logs/last.log", f"{cli} doctor --fix --only gitignore",
            f"{cli} doctor --fix --dry-run", f"HARNESS_MAX_REVIEW_ROUNDS=1 {cli} review --kind pre-pr",
            f"{cli} pr-review --verdict FAIL --critical 1 --important 0 --provider claude_cli --model claude-opus-5-5",
        ):
            with self.subTest(h_ok=ok_cmd):
                self.assertEqual(cg.evaluate_command(ok_cmd, ctx).decision, "allow", msg=ok_cmd)

        # Later deny MUST beat earlier force_ask
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr --reset-rounds && git push origin main", ctx).decision, "deny")

        # 2. Unconsumed agent-step / workflow-executed verdict-shopping locks
        now = state_mod.utc_now_iso()
        state_mod.atomic_write_json(ctx.branch_state_dir, "agent-step.json", {"kind": "pre-pr", "nonce": "n1", "scriptPath": "s.py", "scriptSha256": "a" * 64, "createdAt": now})
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command(f"{cli} pre-pr-run", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr --resume", ctx).decision, "allow")
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr --agent-step-failed timeout", ctx).decision, "allow")

        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {"kind": "pre-pr", "nonce": "n1", "stepIdx": 3, "scriptSha256": "a" * 64, "verdict": {"verdict": "FAIL"}, "resultSha256": "b" * 64, "verifiedAt": now})
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr --agent-step-failed nope", ctx).decision, "deny")
        (ctx.branch_state_dir / "agent-step.json").unlink()
        (ctx.branch_state_dir / "workflow-executed.json").unlink()

        # 3. Late quick_fix guard (clean -> allow; after small_change track or untracked plan -> force_ask)
        self.assertEqual(cg.evaluate_command(f"{cli} quick-fix", ctx).decision, "allow")
        stamps_mod.cmd_track(type("A", (), {"track_class": "small_change", "confidence": 0.9})(), ctx)
        self.assertEqual(cg.evaluate_command(f"{cli} quick-fix", ctx).decision, "force_ask")
        (ctx.branch_state_dir / "track.json").unlink()
        (ws / "docs" / "superpowers" / "plans").mkdir(parents=True)
        (ws / "docs" / "superpowers" / "plans" / "p.md").write_text("# Plan\n", encoding="utf-8")
        self.assertEqual(cg.evaluate_command(f"{cli} track --class quick_fix", ctx).decision, "force_ask")
        shutil.rmtree(ws / "docs")

        # 4. Context7 package install, harness output staging, mobile logs, impeccable live, auditor readonly
        self.assertEqual(cg.evaluate_command("npm install zod@^3.23.0", ctx).decision, "deny")
        stamps_mod.cmd_context7(type("A", (), {"package": "zod", "version": "3.23.8", "source": "locked"})(), ctx)
        self.assertEqual(cg.evaluate_command("npm install zod@^3.23.0", ctx).decision, "allow")
        self.assertEqual(cg.evaluate_command("git add -f .harness/config.json", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command("git add ':(glob)docs/walkthroughs/*.md'", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command("adb logcat", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command("adb logcat -d", ctx).decision, "allow")
        self.assertEqual(cg.evaluate_command("xcrun simctl spawn booted log stream", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command("xcrun simctl spawn booted log stream --last 1m", ctx).decision, "allow")
        self.assertEqual(cg.evaluate_command("npx impeccable live", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command("IMPECCABLE_LIVE_COPY_AGENT=chat npx impeccable live", ctx).decision, "allow")
        self.assertEqual(cg.evaluate_command("IMPECCABLE_LIVE_COPY_AGENT=chat env -u IMPECCABLE_LIVE_COPY_AGENT impeccable live", ctx).decision, "deny")
        self.assertEqual(cg.evaluate_command("rm README.md", ctx, conv_state={"subagentTier": "auditor"}).decision, "deny")
        self.assertEqual(cg.evaluate_command("git status", ctx, conv_state={"subagentTier": "auditor"}).decision, "allow")

        # 5. Second-pass autoQuiet overwrite + fail-closed rejection if wrapped command would violate security
        q_dec = cg.evaluate_command("pytest -q tests", ctx)
        self.assertEqual(q_dec.decision, "allow")
        self.assertIsNotNone(q_dec.overwrite_command)
        self.assertIn("quiet test -- pytest -q tests", q_dec.overwrite_command or "")
        # Already wrapped in quiet -> no double wrap
        self.assertIsNone(cg.evaluate_command(q_dec.overwrite_command or "", ctx).overwrite_command)
        # Telemetry rule_hit recorded
        self.assertTrue(any(m.get("kind") == "rule_hit" and m.get("source") == "hook" for m in state_mod.read_metrics(ws)))


if __name__ == "__main__":
    unittest.main()
