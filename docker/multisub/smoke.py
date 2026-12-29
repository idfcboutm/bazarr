"""Run via docker exec inside a fresh, network-isolated MultiSub test container."""
from pathlib import Path
from time import monotonic, sleep
from urllib.request import urlopen


def check_startup():
    deadline = monotonic() + 150
    while True:
        try:
            with urlopen('http://127.0.0.1:6767/', timeout=5) as response:
                html = response.read()
            break
        except OSError:
            if monotonic() >= deadline:
                raise
            sleep(2)

    assert b'id="root"' in html
    assert Path('/config/config/config.yaml').stat().st_size
    assert Path('/config/db/bazarr.db').stat().st_size
    app = Path('/app/bazarr/bin')
    assert (app / 'bazarr/subtitles/variants.py').is_file()
    assert (app / 'custom_libs/subliminal_patch/variants.py').is_file()
    assert any(b'Forced versions' in js.read_bytes() for js in (app / 'frontend/build').rglob('*.js'))
    print('Bazarr initialized /config and served the MultiSub frontend.')


if __name__ == '__main__':
    check_startup()
