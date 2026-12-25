#!/usr/bin/env python3
"""PreToolUse guard for Bash commands (ADR-0008). Standard library only.

Reads the hook JSON on stdin. Exits 2 with a reason on stderr to block, 0 to allow.

Blocks merging a pull request or enabling auto-merge, pushing to main, commands
that read, copy, source or print a .env file (.env.example is fine), and ones
that would overwrite an existing .env.

This is a guard against mistakes, NOT a security boundary. It reads the command
text and does not run a real shell, so it does not catch, among other things:

- scripts and other languages (`python -c "open('.env')"`, `python -m dotenv list`,
  `perl`, `bash push.sh`, `make`)
- git or shell aliases and functions, and tools not in the lists below
- names built at run time: variables (`git push origin $BRANCH`), or `$(...)`
  as a file name. A `$(...)` push destination is assumed to be the current branch
- recursive searches and copies that reach .env without naming it
  (`grep -r KEY backend`, `cp -r backend elsewhere`)
- git config that sends a plain push to main (upstream, push.default, refspecs)
- the GitHub API called with curl, or a GraphQL query read from a file
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys

MERGE = "merging and auto-merge are the maintainer's call (AGENTS.md)"
PUSH = "pushing to main is not allowed; push a branch and open a pull request"
ENV = "reading, copying or sourcing a .env file is not allowed (.env.example is fine)"
OVERWRITE = "this would overwrite or change a .env file that holds the user's keys (`cp -n` only creates a missing one)"

# Used only when the input or the command can't be parsed.
PHRASES = [
    (r"\bgh\s+pr\s+merge\b|enablePullRequestAutoMerge|mergePullRequest", MERGE),
    (r"\bpush\b[^\n;&|]*\bmain\b|\bpush\b[^\n;&|]*--(mirror|all)\b", PUSH),
    (r"(?<!\w)\.env(?!\.(example|sample|template))(?!\w)", ENV),
]

SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}"}
# Commands that run another command, with the options of theirs that take a value.
WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir"},
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U"},
    "time": {"-o", "-f"},
    "nice": {"-n"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "gtimeout": {"-s", "--signal", "-k", "--kill-after"},
    "xargs": {"-n", "-I", "-P", "-L", "-s", "-d", "-E", "-a"},
    "stdbuf": {"-i", "-o", "-e"},
    "nohup": set(),
    "command": set(),
    "builtin": set(),
    "exec": {"-a"},
    "caffeinate": {"-t", "-w"},
}
# Commands whose file arguments get read, copied or printed.
READERS = set(
    "cat bat tac nl head tail less more most view vi vim nvim nano emacs open code "
    "cut sort uniq wc diff cmp comm paste column fold rev xxd od hexdump strings "
    "base64 base32 md5 md5sum shasum sha256sum mv dd tee tar zip gzip source . pbcopy".split()
)
# The last operand of these is written, not read. Listed: their options that take a value.
COPIERS = {
    "cp": {"-S", "-t", "--suffix", "--target-directory"},
    "ln": {"-S", "-t", "--suffix", "--target-directory"},
    "install": {"-m", "-o", "-g", "-S", "-t", "--target-directory"},
    "scp": {"-i", "-P", "-o", "-F", "-J", "-l", "-c"},
    "rsync": {"-e", "-f", "--rsh", "--filter", "--exclude", "--include"},
}
# These take a pattern or a program first, which is text and not a file.
# Listed: their options that take a value, so that the value is not taken for the pattern.
GREP_OPTIONS = {"-A", "-B", "-C", "-m", "-d", "-D", "--exclude", "--include", "--exclude-dir", "--label"}
PATTERN_READERS = {
    "grep": GREP_OPTIONS,
    "egrep": GREP_OPTIONS,
    "fgrep": GREP_OPTIONS,
    "rg": {"-A", "-B", "-C", "-m", "-g", "-t", "-T", "-M", "-E", "-j", "-r", "--glob", "--type", "--type-not"},
    "ag": {"-A", "-B", "-C", "-m", "-G", "--ignore"},
    "ack": {"-A", "-B", "-C", "-m"},
    "sed": {"-l"},
    "awk": {"-F", "-v"},
    "gawk": {"-F", "-v"},
    "jq": {"-L", "--indent"},
    "yq": set(),
}


class Blocked(Exception):
    pass


class Scanner:
    """Splits shell text into tokens: (kind, value), kind in word/op/redir/sub/heredoc.

    Quotes are removed from words. Every `$(...)`, backtick and `<(...)` becomes a
    ("sub", tokens) entry ahead of the command that uses it.
    """

    def __init__(self, text: str):
        self.text = text
        self.pos = 0

    def scan(self, closing: str = "") -> list:
        tokens: list = []
        word: list[str] | None = None
        heredocs: list = []
        depth = 0
        text = self.text

        def add(piece: str) -> None:
            nonlocal word
            if word is None:
                word = []
            word.append(piece)

        def end_word() -> None:
            nonlocal word
            if word is not None:
                tokens.append(("word", "".join(word)))
                word = None

        while self.pos < len(text):
            c = text[self.pos]
            rest = text[self.pos :]
            if c == "\\":
                if rest[1:2] != "\n":
                    add(rest[1:2])
                self.pos += 2
            elif c == "'":
                end = text.index("'", self.pos + 1)
                add(text[self.pos + 1 : end])
                self.pos = end + 1
            elif c == '"':
                add(self.double_quoted(tokens))
            elif c == "`":
                tokens.append(self.backticks())
                add("$()")
            elif rest.startswith("$(("):  # arithmetic, where << is not a heredoc
                self.pos = text.index("))", self.pos) + 2
                add("$()")
            elif rest.startswith(("$(", "<(", ">(")):
                self.pos += 2
                tokens.append(("sub", self.scan(")")))
                add("$()")
            elif c == "#" and word is None:
                end = text.find("\n", self.pos)
                self.pos = len(text) if end < 0 else end
            elif c in " \t":
                end_word()
                self.pos += 1
            elif c == "\n":
                end_word()
                tokens.append(("op", ";"))
                self.pos += 1
                for heredoc in heredocs:
                    self.heredoc_body(heredoc, tokens)
                heredocs = []
            elif c in "<>" or rest.startswith("&>"):
                if word is not None and "".join(word).isdigit():
                    word = None  # the 2 in 2>&1 is not an argument
                end_word()
                op = re.match(r"<<<|<<-|<<|&>>|&>|>>|>&|<&|>\||<>|<|>", rest).group()
                self.pos += len(op)
                if op in ("<<", "<<-"):
                    heredoc = {"delimiter": "", "quoted": False, "body": "", "tabs": op == "<<-"}
                    self.delimiter(heredoc)
                    heredocs.append(heredoc)
                    tokens.append(("heredoc", heredoc))
                else:
                    tokens.append(("redir", op))
            elif c in ";&|()":
                end_word()
                self.pos += 1
                if c == "(":
                    depth += 1
                elif c == ")":
                    if depth == 0 and closing == ")":
                        return tokens
                    depth -= 1
                tokens.append(("op", c))
            else:
                add(c)
                self.pos += 1
        if closing:
            raise ValueError("unterminated substitution")
        end_word()
        return tokens

    def double_quoted(self, tokens: list) -> str:
        out: list[str] = []
        self.pos += 1
        text = self.text
        while self.pos < len(text):
            c = text[self.pos]
            if c == '"':
                self.pos += 1
                return "".join(out)
            if c == "\\" and text[self.pos + 1 : self.pos + 2] in ('"', "\\", "$", "`", "\n"):
                out.append(text[self.pos + 1].strip("\n"))
                self.pos += 2
            elif c == "`":
                tokens.append(self.backticks())
                out.append("$()")
            elif text.startswith("$(", self.pos):
                self.pos += 2
                tokens.append(("sub", self.scan(")")))
                out.append("$()")
            else:
                out.append(c)
                self.pos += 1
        raise ValueError("unterminated double quote")

    def backticks(self) -> tuple:
        end = self.text.index("`", self.pos + 1)
        inner = self.text[self.pos + 1 : end]
        self.pos = end + 1
        return ("sub", Scanner(inner).scan())

    def delimiter(self, heredoc: dict) -> None:
        match = re.compile(r"[ \t]*((?:'[^']*'|\"[^\"]*\"|\\.|[^\s;&|<>()'\"\\])+)").match(self.text, self.pos)
        if not match:
            raise ValueError("heredoc without a delimiter")
        raw = match.group(1)
        heredoc["quoted"] = any(q in raw for q in "'\"\\")
        heredoc["delimiter"] = re.sub(r"['\"\\]", "", raw)
        self.pos = match.end()

    def heredoc_body(self, heredoc: dict, tokens: list) -> None:
        lines, closed = [], False
        while self.pos < len(self.text):
            end = self.text.find("\n", self.pos)
            end = len(self.text) if end < 0 else end
            line = self.text[self.pos : end]
            self.pos = end + 1
            if (line.lstrip("\t") if heredoc["tabs"] else line) == heredoc["delimiter"]:
                closed = True
                break
            lines.append(line)
        if not closed:  # don't let an unclosed body hide the lines after it
            raise ValueError("unterminated heredoc")
        heredoc["body"] = "\n".join(lines)
        if not heredoc["quoted"]:  # the shell runs substitutions in an unquoted body
            body = Scanner(heredoc["body"])
            while body.pos < len(body.text):
                if body.text[body.pos] == "\\":
                    body.pos += 2  # an escaped backtick or $ is only text
                elif body.text[body.pos] == "`":
                    tokens.append(body.backticks())
                elif body.text.startswith("$((", body.pos):
                    body.pos += 3
                elif body.text.startswith("$(", body.pos):
                    body.pos += 2
                    tokens.append(("sub", body.scan(")")))
                else:
                    body.pos += 1


def braces(word: str) -> list[str]:
    """`a{b,c}` as the words the shell would make of it. Left as it is past 200
    words: each group multiplies them, and JSON looks like many groups."""
    if any(c.isspace() for c in word):
        return [word]
    done, todo = [], [word]
    while todo:
        if len(done) + len(todo) > 200:
            return [word]
        current = todo.pop()
        match = re.search(r"\{([^{},]*,[^{}]*)\}", current)
        if match:
            head, tail = current[: match.start()], current[match.end() :]
            # Reversed, so that pop() takes them in the shell's order.
            todo += [head + part + tail for part in reversed(match.group(1).split(","))]
        else:
            done.append(current)
    return done


def is_env_file(path: str) -> bool:
    return any(is_env_name(os.path.basename(word)) for word in braces(path))


def is_env_name(name: str) -> bool:
    if name.endswith((".example", ".sample", ".template")):
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    # A glob such as .env* or .en? that would match .env
    return name.startswith(".") and any(c in name for c in "*?[") and (fnmatch.fnmatch(".env", name) or name.startswith(".env"))


def names_env_file(arg: str) -> bool:
    """True for a path, or a path after `=`, `@`, `<` or `rev:`."""
    return any(is_env_file(part) for part in re.split(r"[=@<:]", arg))


def positionals(args: list[str], with_value: set) -> list[str]:
    """The arguments that are neither options nor option values."""
    out, skip = [], False
    for i, arg in enumerate(args):
        if skip:
            skip = False
        elif arg == "--":
            return out + args[i + 1 :]
        elif arg.startswith("-") and arg != "-":
            skip = arg in with_value
        else:
            out.append(arg)
    return out


def without_exclusions(name: str, args: list[str]) -> list[str]:
    """Drop `--exclude x` (and `diff -x x`): naming a file to leave out does not read it."""
    flags = {"--exclude", "-x"} if name == "diff" else {"--exclude"}
    out, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in flags:
            skip = True
        elif not arg.startswith("--exclude="):
            out.append(arg)
    return out


class Guard:
    def __init__(self, cwd: str):
        self.cwd = cwd
        self.switched_to: str | None = None  # set by `git switch`/`checkout` in this command

    def check(self, text: str) -> None:
        self.walk(Scanner(text).scan())

    def walk(self, tokens: list) -> None:
        words: list[str] = []
        stdin: list[dict] = []  # heredocs and here-strings
        redirect = ""
        for kind, value in [*tokens, ("op", ";")]:
            if kind == "sub":
                self.walk(value)
            elif kind == "redir":
                redirect = value
            elif kind == "heredoc":
                stdin.append(value)
            elif kind == "word" and redirect:
                if redirect in ("<", "<>") and is_env_file(value):
                    raise Blocked(ENV)
                if ">" in redirect and redirect != "<>" and is_env_file(value):
                    self.overwrite(value)
                if redirect == "<<<":
                    stdin.append({"body": value})
                redirect = ""
            elif kind == "word":
                words.append(value)
            else:
                if words:
                    self.command(words, stdin)
                words, stdin, redirect = [], [], ""

    def command(self, words: list[str], stdin: list[dict]) -> None:
        while words:
            name = os.path.basename(words[0])
            if words[0] in KEYWORDS or re.match(r"[A-Za-z_]\w*\+?=", words[0]):
                words = words[1:]
            elif name in WRAPPERS:
                words = self.unwrap(name, words[1:])
            else:
                break
        if not words:
            return
        name, args = os.path.basename(words[0]), words[1:]

        if name in SHELLS:
            for i, arg in enumerate(args):
                if re.fullmatch(r"-[a-z]*c[a-z]*", arg):
                    rest = positionals(args[i + 1 :], set())
                    if rest:
                        self.check(rest[0])
                    return
            if any(is_env_file(a) for a in args):
                raise Blocked(ENV)
            for heredoc in stdin:
                self.check(heredoc["body"])
        elif name == "eval":
            self.check(" ".join(args))
        elif name in ("cd", "pushd"):
            target = positionals(args, set())
            if target:
                self.cwd = os.path.join(self.cwd, os.path.expanduser(target[0]))
        elif name == "git":
            self.git(args)
        elif name == "gh":
            self.gh(args)
        elif name == "curl":
            if any(re.search(r"[@<]|^file:|^--upload-file=", a) and names_env_file(a) for a in args):
                raise Blocked(ENV)
            if any(a in ("-T", "--upload-file") and is_env_file(b) for a, b in zip(args, args[1:])):
                raise Blocked(ENV)
        elif name == "find":
            self.find(args)
        elif name in PATTERN_READERS:
            self.pattern_reader(name, args)
        elif name in COPIERS:
            self.copy(name, args)
        elif name in READERS:
            if any(names_env_file(a) for a in without_exclusions(name, args)):
                raise Blocked(ENV)

    def copy(self, name: str, args: list[str]) -> None:
        operands = [word for o in positionals(without_exclusions(name, args), COPIERS[name]) for word in braces(o)]
        into_folder = name in ("cp", "ln", "install") and any(
            a == "-t" or a.startswith("--target-directory") for a in args
        )
        destination = operands.pop() if len(operands) > 1 and not into_folder else ""
        if any(names_env_file(o) for o in operands):
            raise Blocked(ENV)
        if names_env_file(destination):
            no_clobber = name == "cp" and any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*|--no-clobber", a) for a in args)
            if not no_clobber:
                self.overwrite(destination)

    def overwrite(self, path: str) -> None:
        """Block writing to a .env that exists, or that can't be checked. It is never opened."""
        if ":" in path or "$" in path:  # on another host, or named at run time
            raise Blocked(OVERWRITE)
        if any(os.path.lexists(os.path.join(self.cwd, os.path.expanduser(word))) for word in braces(path)):
            raise Blocked(OVERWRITE)

    def unwrap(self, name: str, args: list[str]) -> list[str]:
        """Drop a wrapper's own options and return the command it runs."""
        i = 0
        while i < len(args) and args[i].startswith("-"):
            if name == "env" and args[i] in ("-S", "--split-string") and i + 1 < len(args):
                self.check(args[i + 1])
            if name == "command" and args[i] in ("-v", "-V"):
                return []  # only looks the name up
            i += 2 if args[i] in WRAPPERS[name] or args[i] == "-S" else 1
        if name in ("timeout", "gtimeout"):
            i += 1  # the duration
        return args[i:]

    def pattern_reader(self, name: str, args: list[str]) -> None:
        with_value = PATTERN_READERS[name]
        operands, reads, pattern_given = [], [], False
        rest = iter(args)
        for arg in rest:
            if arg in ("-e", "--regexp", "--expression"):
                next(rest, "")
                pattern_given = True
            elif arg in ("-f", "--file"):
                reads.append(next(rest, ""))
                pattern_given = True
            elif name == "jq" and arg in ("--arg", "--argjson", "--rawfile", "--slurpfile"):
                next(rest, "")  # the variable's name
                value = next(rest, "")
                if arg in ("--rawfile", "--slurpfile"):
                    reads.append(value)
            elif arg in with_value or (re.fullmatch(r"-[a-zA-Z]{2,}", arg) and "-" + arg[-1] in with_value):
                next(rest, "")
            elif arg.startswith(("--regexp=", "--expression=")):
                pattern_given = True
            elif arg.startswith("--file="):
                reads.append(arg)
                pattern_given = True
            elif not arg.startswith("-"):
                operands.append(arg)
        reads += operands if pattern_given else operands[1:]
        if any(names_env_file(f) for f in reads):
            raise Blocked(ENV)

    def find(self, args: list[str]) -> None:
        searched = any(
            a in ("-name", "-iname", "-path")
            and (is_env_file(b) or ("env" in b and fnmatch.fnmatch(".env", os.path.basename(b))))
            for a, b in zip(args, args[1:])
        )
        for i, arg in enumerate(args):
            if arg in ("-exec", "-execdir", "-ok"):
                command = []
                for word in args[i + 1 :]:
                    if word in (";", "+"):
                        break
                    command.append(".env" if word == "{}" and searched else word)
                self.command(command, [])

    def git(self, args: list[str]) -> None:
        cwd, i = self.cwd, 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                cwd = os.path.join(cwd, os.path.expanduser(args[i + 1]))
            i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
        if i >= len(args):
            return
        verb, rest = args[i], args[i + 1 :]
        if verb == "push":
            self.push(rest, cwd)
            return
        if verb in ("switch", "checkout"):
            self.switch(rest, cwd)
            return
        rest = [a for a in rest if not a.startswith((":!", ":^", ":(exclude"))]  # pathspecs left out
        if verb == "grep":
            self.pattern_reader("grep", rest)
        elif verb in ("show", "diff", "cat-file", "blame", "log"):
            if verb == "log" and not any(re.match(r"-[pu]$|-U|--patch|--unified", a) for a in rest):
                return  # lists commits, prints no file content
            if any(names_env_file(a) for a in positionals(rest, {"--grep", "-S", "-G", "--author", "--format"})):
                raise Blocked(ENV)

    def switch(self, args: list[str], cwd: str) -> None:
        """Remember the branch a later push in this command would be on."""
        for flag, value in zip(args, args[1:]):
            if re.fullmatch(r"-[a-zA-Z]*[bBcC]|--create|--force-create|--orphan", flag):
                self.switched_to = value  # a new branch
                return
        if "--" in args[:-1]:
            return  # what follows `--` is files to restore, so the branch stays
        target = positionals(args, set())
        if len(target) == 1 and self.run_git(cwd, "for-each-ref", f"refs/heads/{target[0]}", f"refs/remotes/*/{target[0]}"):
            self.switched_to = target[0]

    def push(self, args: list[str], cwd: str) -> None:
        if {"--mirror", "--all", "--branches"} & set(args):
            raise Blocked(PUSH)
        refspecs = positionals(args, {"-o", "--push-option", "--repo", "--receive-pack", "--exec"})[1:]
        if not refspecs:
            if "--tags" in args:
                return
            refspecs = ["HEAD"]
        for refspec in refspecs:
            source, colon, destination = refspec.lstrip("+").partition(":")
            destination = destination if colon else source
            if not destination or "*" in destination:  # "matching" or a wildcard
                raise Blocked(PUSH)
            if destination in ("HEAD", "@", "$()"):
                destination = self.branch(cwd)
            if re.sub(r"^(refs/)?heads/", "", destination) == "main":
                raise Blocked(PUSH)

    def branch(self, cwd: str) -> str:
        return self.switched_to or self.run_git(cwd, "branch", "--show-current")

    def run_git(self, cwd: str, *args: str) -> str:
        """A read-only git query. Empty when there is no repository."""
        try:
            return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    def gh(self, args: list[str]) -> None:
        words = positionals(args, {"-R", "--repo"})
        if words[:2] == ["pr", "merge"]:
            raise Blocked(MERGE)
        if words[:2] == ["repo", "edit"] and {"--enable-auto-merge", "--enable-auto-merge=true"} & set(args):
            raise Blocked(MERGE)
        if words[:1] != ["api"]:
            return
        joined = " ".join(args)
        if re.search(r"enablePullRequestAutoMerge|mergePullRequest|enqueuePullRequest|mergeBranch", joined):
            raise Blocked(MERGE)
        method = re.search(r"(?:^| )(?:-X ?|--method[ =])([A-Za-z]+)", joined)
        has_fields = any(re.match(r"-[fF]|--(raw-)?field|--input", a) for a in args)
        if (method.group(1).upper() if method else "POST" if has_fields else "GET") == "GET":
            return
        if any(re.search(r"/pulls/[^/]+/merge$|/merges$", a) for a in args):
            raise Blocked(MERGE)
        if any(re.search(r"/git/refs/heads/main$", a) for a in args):
            raise Blocked(PUSH)


def phrase_check(text: str) -> str | None:
    for pattern, reason in PHRASES:
        if re.search(pattern, text):
            return f"could not parse this, and it contains a guarded phrase: {reason}"
    return None


def decide(raw: str) -> str | None:
    """The reason to block, or None to allow."""
    try:
        event = json.loads(raw)
        command = event["tool_input"]["command"]
        cwd = event.get("cwd") or os.getcwd()
        if not isinstance(command, str):
            raise TypeError("command is not text")
    except Exception:
        return phrase_check(raw)
    try:
        Guard(cwd).check(command)
    except Blocked as blocked:
        return str(blocked)
    except Exception:  # unbalanced quotes, very deep nesting, or a bug here
        return phrase_check(command)
    return None


def main() -> int:
    reason = decide(sys.stdin.read())
    if reason is None:
        return 0
    print(f"Blocked by .claude/hooks/guard_bash.py: {reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
