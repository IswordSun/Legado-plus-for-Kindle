"""Production text spans, source offsets and device-only storage in LegadoLab."""
from android_groups_replay import initialize, phone, server


def run():
    initialize()
    with server(nutstore=True) as lab:
        def inspect(**kwargs):
            return phone(lab, "themes", **kwargs)["result"]

        info = inspect(check=True)
        assert info["pinch"], info
        print("PASS two-finger zoom focus, drag limits, reset and orientation change")
        assert info["ok"] and info["placements"] == 2 and info["window"] == 24000, info
        assert info["size"] == 19 and info["indent"] and not info["skip"], info
        print("PASS mixed images, local fonts, notes, indentation, fixed pages and 33,000 paragraphs")
        prev = inspect(legacy=25)
        assert prev["size"] == 25 and not prev["indent"] and not prev["skip"], prev
        assert inspect(malformed=True) == prev
        assert inspect(legacy=65)["size"] == 19
        saved = inspect(limits=True, preset=1)
        assert saved["slots"] == [42, 12, None] and saved["skip"] and saved["size"] == 16, saved
        assert inspect(legacy=18) == saved
        assert not lab.calls
        print("PASS legacy size, malformed data, both setting limits, slot boundaries and no DAV writes")


if __name__ == "__main__":
    run()
