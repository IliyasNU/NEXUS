# PyInstaller: two programs that share one folder. Both have a console that nobody sees (CREATE_NO_WINDOW), because a
# program without one has no standard output, and the window reads the keys from there.
from PyInstaller.utils.hooks import collect_submodules

hidden = [*collect_submodules("uvicorn"), *collect_submodules("nexus2"), "win32timezone"]
unused = ["tkinter", "unittest", "pytest", "test", "pydoc", "IPython", "numpy"]


def program(script, name):
    a = Analysis([script], hiddenimports=hidden, excludes=unused)
    return a, EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=name, console=True, icon="out/NEXUS2.ico", upx=False)


service, service_exe = program("service.py", "nexus2-service")
host, host_exe = program("host.py", "nexus2-host")
COLLECT(service_exe, host_exe, service.binaries, service.datas, host.binaries, host.datas, name="app", upx=False)
