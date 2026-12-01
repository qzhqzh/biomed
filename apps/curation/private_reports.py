"""Publish a complete organizer report once, readable only by its owner."""

import json
import os
import tempfile


def save_private(report, output):
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=output.parent, encoding="utf-8") as f:
        if isinstance(report, str):
            f.write(report)
        else:
            json.dump(report, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.flush()
        os.link(f.name, output)
