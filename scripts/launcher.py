"""What PriceTracker.exe runs: the app, or, with --check FOLDER, a quick try-out of the packed program.

The release workflow runs the check before it publishes, because a packed program can miss a file
that is there when the same code runs from its folder.
"""

import sys
import traceback
from pathlib import Path


def check(folder: Path) -> None:
    import tkinter as tk

    import certifi
    import lxml.etree  # noqa: F401

    from price_tracker import demo, gui
    from price_tracker.db import Database
    from price_tracker.fetcher import Fetcher
    from price_tracker.settings import Settings
    from price_tracker.tracker import check_all

    if not Path(certifi.where()).is_file():
        raise RuntimeError("the certificates for https are not packed")
    database, shop = Database(folder / "test.db"), demo.DemoShop().start()
    demo.seed(database, shop)
    if not any(result.ok for result in check_all(database, Fetcher(delay=0), Settings())):
        raise RuntimeError("no price was read from the example shop")
    root = tk.Tk()
    gui.App(root, folder / "test.db")
    root.update()
    root.destroy()


def main() -> int:
    if sys.argv[1:2] != ["--check"]:
        from price_tracker.gui import main as start

        start()
        return 0
    folder = Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    try:
        check(folder)
    except BaseException:  # a packed window has no console, so the reason goes to a file
        (folder / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        return 1
    (folder / "ok.txt").write_text("ok", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
