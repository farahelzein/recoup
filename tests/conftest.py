from recoup.engine import install


def pytest_configure(config):
    install()  # before any test starts, so that parallel workers do not all do it at once
