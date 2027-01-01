"""Photo context for Jinja2 templates.

Reads CF metadata + focal points JSON files (committed in repo) and exposes
a callable ``PhotoContext`` that templates use as ``photos(key)``.

No external dependencies — works purely from the committed JSON metadata.
"""

import re

from jinja2 import Undefined

_ADDITIONAL = re.compile(r"(.+)-(\d+)")


def _base_name(key: object) -> str:
    """Return the base name of the primary photo for *key*.

    Numbers, also as text, are padded to three digits: 7 → "007". Anything else
    is used as it is: "hrad-bouzov".

    Raises:
        jinja2.UndefinedError: If the template passed a column that does not exist.
    """
    if isinstance(key, Undefined):
        int(key)  # raises UndefinedError that names the column
    if isinstance(key, float) and key.is_integer():
        key = int(key)
    text = "" if key is None else str(key).strip()
    return f"{int(text):03d}" if text.isascii() and text.isdigit() else text


class PhotoContext:
    """Callable that returns photo data for a given key.

    Exposed in Jinja2 templates as ``photos``:

        {% set imgs = photos(record.id_radku) %}
        {% if imgs.has_photos %}
          {% from "_picture.html" import picture %}
          {{ picture(imgs.primary, sizes="330px", alt=record.nazev, size="thumb") }}
        {% endif %}

    ``focal_points`` is expected to be already normalized — keys are base names
    without extension (``"047"``, ``"047-1"``). Normalization + duplicate/legacy
    warnings live in :func:`krizky_photos.focal.load_focal_points`.
    """

    def __init__(
        self,
        cf_meta: dict,
        focal_points: dict,
        base_url: str,
        formats: list[dict],
        sizes: list[dict],
    ) -> None:
        self._cf_meta = cf_meta
        self._focal_points = focal_points
        self._base_url = base_url.rstrip("/")
        # Only non-JPEG formats go into <source> elements; JPEG is the <img> fallback.
        self._source_formats = [f for f in formats if f["format"] != "jpg"]
        self._sizes = sizes

        # {"007": ["007-1", "007-3"]}, sorted by number; the numbers may have gaps.
        numbered: dict[str, list[tuple[int, str]]] = {}
        for name in cf_meta:
            if m := _ADDITIONAL.fullmatch(name):
                numbered.setdefault(m.group(1), []).append((int(m.group(2)), name))
        self._additional = {
            base: [name for _, name in sorted(names)] for base, names in numbered.items()
        }

    @property
    def focal_points(self) -> dict:
        """Normalized focal_points dict, exposed for injection into the page."""
        return self._focal_points

    def __call__(self, key) -> dict:
        """Return photo data dict for *key*, usually a row number.

        A key without photos, None included, gives ``has_photos`` False.

        Structure::

            {
                "primary":    photo_dict | None,
                "additional": [photo_dict, ...],   # 007-1, 007-2, …
                "all":        [primary, *additional],
                "count":      int,
                "has_photos": bool,
            }
        """
        base = _base_name(key)
        primary = self._build_photo_dict(base)
        photos = [self._build_photo_dict(name) for name in self._additional.get(base, [])]
        additional = [photo for photo in photos if photo]

        all_photos = ([primary] if primary else []) + additional
        return {
            "primary": primary,
            "additional": additional,
            "all": all_photos,
            "count": len(all_photos),
            "has_photos": bool(all_photos),
        }

    def _build_photo_dict(self, base_name: str) -> dict | None:
        """Build a photo data dict for *base_name* (e.g. ``"007"`` or ``"007-1"``)."""
        entry = self._cf_meta.get(base_name)
        if not entry:
            return None

        # Skip internal metadata keys (prefixed with _).
        variant_dims = {k: v for k, v in entry.items() if not k.startswith("_")}
        if not variant_dims:
            return None

        # Build per-size variant dict with pre-computed URLs.
        variants: dict[str, dict] = {}
        for size_cfg in self._sizes:
            size_name = size_cfg["name"]
            dims = variant_dims.get(size_name)
            if dims:
                variants[size_name] = {
                    "url": f"{self._base_url}/{base_name}_{size_name}.jpg",
                    "w": dims["w"],
                    "h": dims["h"],
                }

        if not variants:
            return None

        # Largest available variant (last size_cfg that has metadata).
        largest_name = next(
            (s["name"] for s in reversed(self._sizes) if s["name"] in variants),
            next(iter(variants)),
        )
        largest = variants[largest_name]

        # Build srcset strings per format.
        sources: list[dict] = []
        jpg_parts: list[str] = []

        all_formats = [*self._source_formats, {"format": "jpg", "mime": "image/jpeg"}]
        for fmt_cfg in all_formats:
            fmt = fmt_cfg["format"]
            parts: list[str] = []
            for size_cfg in self._sizes:
                size_name = size_cfg["name"]
                dims = variant_dims.get(size_name)
                if dims:
                    url = f"{self._base_url}/{base_name}_{size_name}.{fmt}"
                    parts.append(f"{url} {dims['w']}w")

            if fmt == "jpg":
                jpg_parts = parts
            elif parts:
                sources.append({"mime": fmt_cfg["mime"], "srcset": ", ".join(parts)})

        return {
            "base_name": base_name,
            "sources": sources,  # list of {mime, srcset} for <source>
            "srcset": ", ".join(jpg_parts),  # JPEG srcset for <img>
            "src": f"{self._base_url}/{base_name}_{largest_name}.jpg",
            "variants": variants,  # {size_name: {url, w, h}}
            "width": largest["w"],
            "height": largest["h"],
            "focal_point": self._focal_points.get(base_name),
        }
