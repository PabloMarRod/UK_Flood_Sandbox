# UK Flood Sandbox for Windows: double-click to start, with no console window.
# (Python from python.org opens .pyw files with its windowless launcher. The loading page opens in your browser.)
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().with_name("launcher.py")), run_name="__main__")
