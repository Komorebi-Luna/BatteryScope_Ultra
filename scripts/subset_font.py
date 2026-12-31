# SPDX-License-Identifier: GPL-3.0-only
"""Build the redistributable Simplified Chinese UI fallback from Noto Sans SC.

Usage: python scripts/subset_font.py /path/to/NotoSansSC[wght].ttf
Source: https://github.com/google/fonts/tree/main/ofl/notosanssc
Requires fonttools. Keep assets/OFL.txt with the subset.
"""
from pathlib import Path
import sys

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parent.parent


def main(source):
    font = TTFont(source)
    # Static strings plus GB2312 for common marketing names and Windows paths.
    chars = "".join(f.read_text(encoding="utf8") for f in [
        ROOT / "app.py", ROOT / "charge.py", ROOT / "windows_runtime.py",
        *(ROOT / "ui").glob("*.py")])
    chars += "".join(bytes([a,b]).decode("gb2312","ignore")
                     for a in range(0xa1,0xf8) for b in range(0xa1,0xff))
    options = subset.Options()
    options.name_IDs = ["*"]
    sub = subset.Subsetter(options=options)
    sub.populate(text=chars)
    sub.subset(font)
    font = instantiateVariableFont(font, {"wght":425}, inplace=True)
    for r in font["name"].names:
        if r.nameID in (1,2,3,4,6,16,17):
            value = {2:"Regular",17:"Regular",6:"BatteryScopeUISC-Regular",3:"BatteryScopeUISC-2.0"}.get(r.nameID,"BatteryScope UI SC")
            r.string = value.encode(r.getEncoding())
    font.save(ROOT / "assets" / "BatteryScopeUI.ttf")


if __name__ == "__main__":
    main(sys.argv[1])

