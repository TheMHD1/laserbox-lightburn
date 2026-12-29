# Windows build

The native launcher uses .NET Framework 4.8. The installer is a per-user Inno Setup 6 package. Both downloads carry the same isolated CPython runtime, Pillow, dashboard, camera tools, shop modules, CLI and sample jobs. No Python install or package download happens on the user's computer.

For the owner guide see [Windows](../docs/WINDOWS.md). To build, use a clean x64 Windows environment with Inno Setup 6 and the .NET Framework compiler. From the repository root, run the following commands in PowerShell.

```powershell
py -3 -m pip install --only-binary=:all: Pillow==13.0.0
py -3 windows/build.py
```

The builder checks the embedded distribution and wheel against pinned SHA-256 values. Inspect `dist/windows` for the installer, portable ZIP, example ZIP and checksums. To verify a release, use `py -3 windows/smoke.py` **on a disposable Windows runner**. That test installs and uninstalls a copy for the current user. It starts a loopback simulator and submits each sample to the simulated queue for inspection and cancellation.

The public release uses the exact artifacts from the Windows build job. The GitHub workflow has read-only repository access.
