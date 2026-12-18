# /// script
# requires-python = ">=3.12"
# dependencies = ["fonttools==4.69.1", "brotli==1.2.1"]
# ///

import re
from pathlib import Path
from shutil import copyfile, which
from subprocess import run
from tempfile import TemporaryDirectory

from fontTools import subset

TABLER_VERSION = "3.55.0"
WEB = Path(__file__).resolve().parents[1] / "obox"
VENDOR = WEB / "static/vendor/tabler-icons"
ICON = r"ti-[a-z][a-z0-9-]*"

CSS = """/* Tabler Icons {version} · Obox subset. See ../tabler-icons.LICENSE. */
@font-face {{
  font-family: "tabler-icons";
  src: url("./fonts/tabler-icons.woff2") format("woff2");
  font-display: block;
}}
.ti {{
  font-family: "tabler-icons";
  font-size: 1.25rem;
  font-style: normal;
  font-weight: normal;
  line-height: 1;
}}
"""


def main() -> None:
    names = {
        icon
        for template in [*(WEB / "templates").rglob("*.html"), *(WEB / "static").glob("*.js")]
        for icon in re.findall(rf"\b{ICON}\b", template.read_text(encoding="utf-8"))
    }
    if not names:
        raise SystemExit("No Tabler icon classes found in Obox templates.")
    if not (pnpm := which("pnpm")):
        raise SystemExit("Install pnpm to build the Obox icon font.")

    with TemporaryDirectory(prefix="obox-tabler-") as workspace:
        source = Path(workspace)
        (source / "package.json").write_text('{"private":true}\n', encoding="utf-8")
        run(  # noqa: S603
            [
                pnpm,
                "add",
                "--ignore-scripts",
                "--save-exact",
                f"@tabler/icons-webfont@{TABLER_VERSION}",
            ],
            cwd=source,
            check=True,
        )
        dist = source / "node_modules/@tabler/icons-webfont/dist"
        upstream = (dist / "tabler-icons.min.css").read_text(encoding="utf-8")
        codepoints = dict(re.findall(rf'\.({ICON}):before\{{content:"\\([\da-f]+)"\}}', upstream))
        if missing := names - codepoints.keys():
            raise SystemExit(f"Unknown Tabler icons: {', '.join(sorted(missing))}")

        output = source / "tabler-icons.woff2"
        subset.main(
            [
                str(dist / "fonts/tabler-icons.woff2"),
                "--unicodes=" + ",".join(sorted({codepoints[name] for name in names})),
                "--no-ignore-missing-unicodes",
                "--flavor=woff2",
                f"--output-file={output}",
            ]
        )
        (VENDOR / "fonts").mkdir(parents=True, exist_ok=True)
        copyfile(output, VENDOR / "fonts/tabler-icons.woff2")
        rules = "".join(
            f'.{name}::before {{ content: "\\{codepoints[name]}"; }}\n' for name in sorted(names)
        )
        (VENDOR / "tabler-icons.min.css").write_text(
            CSS.format(version=TABLER_VERSION) + rules,
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
