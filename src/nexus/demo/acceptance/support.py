import subprocess
import sys


def todo(*arguments, stdin=""):
    """Run the program as a user would. Returns exit code, output lines and error text."""
    command = [sys.executable, "-m", "todo", *arguments]
    result = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=30)
    return result.returncode, result.stdout.splitlines(), result.stderr


def session(*commands):
    """Several commands in one process."""
    return todo("repl", stdin="".join(f"{command}\n" for command in commands))
