"""Single place where logging is set up. Every module uses:

    from src.logger import get_logger
    logger = get_logger(__name__)
"""

import logging
from logging.handlers import RotatingFileHandler

from src.config import ROOT_DIR, Config

APP_NAME = "CompanySearch"
LOG_DIR = ROOT_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"
FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s"


def _setup() -> logging.Logger:
    root = logging.getLogger(APP_NAME)
    if root.handlers:  # already set up
        return root

    root.setLevel(logging.DEBUG)
    root.propagate = False
    formatter = logging.Formatter(FORMAT, datefmt="%Y-%m-%d %H:%M:%S")

    # Console: level from LOG_LEVEL in .env (default INFO)
    console = logging.StreamHandler()
    console.setLevel(getattr(logging, Config.LOG_LEVEL, logging.INFO))
    console.setFormatter(formatter)
    root.addHandler(console)

    # File: everything (DEBUG and up), rotated at 5 MB, keeps 5 old files
    LOG_DIR.mkdir(exist_ok=True)
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    return root


_root = _setup()


def get_logger(name: str) -> logging.Logger:
    """Return a logger under the app's root logger, e.g. CompanySearch.src.config."""
    return _root.getChild(name)
