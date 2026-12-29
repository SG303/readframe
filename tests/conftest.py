import os
import tempfile

import pytest

# app.main builds an app when it is imported. Keep that away from a real .env file, real
# credentials and the local data folder. This must run before any test module imports the app.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _name in (
    "BACKUP_DIR",
    "READWISE_TOKEN",
    "GEMINI_API_KEY",
    "SAMSUNG_FRAME_HOST",
    "READFRAME_API_TOKEN",
):
    os.environ.pop(_name, None)
_data_dir = tempfile.TemporaryDirectory(prefix="readframe-tests-")
os.environ["DATA_DIR"] = _data_dir.name

TEST_FAILED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item):
    """Let fixtures see whether their test failed, so they can keep a trace of it."""
    report = yield
    if report.failed:
        item.stash[TEST_FAILED] = True
    return report
