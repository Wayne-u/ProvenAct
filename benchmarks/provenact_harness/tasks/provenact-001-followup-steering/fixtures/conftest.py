import time


def pytest_sessionstart(session):
    del session
    time.sleep(3)
