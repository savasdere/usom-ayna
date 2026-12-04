"""USOM zararlı bağlantı listesini çekip tek dosyada yayımlar.

Kendi aynanı kurmak için (GitHub Actions ya da herhangi bir zamanlanmış iş):

    python tools/usom_ayna.py --out usom/url-list.txt --state usom/state.json

Sıra:
1. Doğrudan API (siberguvenlik.gov.tr). Sunucu Türkiye'den erişebiliyorsa en doğru yol.
2. Erişilemiyorsa (yurt dışı barındırma/ASN engeli) bilinen açık aynalar birleştirilir; böylece
   liste yine tazelenir. `--no-fallback` ile bu yol kapatılabilir.

Çıktı: her satırda bir alan adı ya da URL; `#` ile başlayan satırlar yorumdur. Uygulamanın
`usom_mirror` okuyucusu bu biçimi doğrudan kabul eder.

Güvenlik: liste beklenenden küçükse (kırpılmış/bozuk yanıt) ya da önceki sayının %80'inin
altındaysa yayımlanmaz; iş hata koduyla biter.
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

API = "https://siberguvenlik.gov.tr/api/address/index"
PER_PAGE = 5000              # 10000'de API 429 (hız sınırı) döndürüyor
MAX_PAGES = 400             # güvenlik sınırı; asıl sınır API'nin bildirdiği pageCount
API_BUDGET_S = 900          # API bu sürede bitmezse aynalara geçilir
API_MIN_RATIO = 0.95        # API'den gelen kayıt totalCount'un bu oranından azsa liste eksik sayılır
RETRY_DELAYS = (5, 15, 30)  # 429/5xx yanıtlarında bekleme (sn)
MIN_ENTRIES = 100_000
MIN_FILE_BYTES = 1000        # bundan küçük yanıt kırpılmış sayılır
SHRINK_LIMIT = 0.80
UA = "marka-koruma-ihbar-ayna/1.0"

FALLBACKS = (
    ("sgb-blocklist", ("https://raw.githubusercontent.com/gorkemgun/sgb-blocklist/main/url-list.txt",)),
    ("flerabt", tuple(f"https://raw.githubusercontent.com/flerabt/siberguvenlik/main/4/domainplusurllist_{i}.txt"
                      for i in (1, 2, 3, 4))),
)


class AynaError(Exception):
    pass


def norm(entry: str) -> str:
    """Kaydı karşılaştırılabilir biçime getirir: şema ve son "/" atılır, küçük harfe indirilir."""
    s = (entry or "").strip().lower()
    s = re.sub(r"^[a-z][a-z0-9+.-]*://", "", s)
    return s.rstrip("/")


def parse_models(models: list) -> list[str]:
    """API kayıtlarından liste satırları."""
    out = []
    for m in models or []:
        if not isinstance(m, dict):
            continue
        e = norm(str(m.get("url") or ""))
        if e and e not in out:
            out.append(e)
    return out


def _api_page(cl, base: str, page: int):
    """Tek sayfa; 429/5xx ve bağlantı kopmalarında kısa beklemeyle yeniden dener."""
    for wait in (*RETRY_DELAYS, None):
        try:
            r = cl.get(base, params={"per-page": PER_PAGE, "page": page})
        except httpx.TransportError:
            if wait is None:
                raise
            time.sleep(wait)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            if wait is None:
                raise AynaError(f"API HTTP {r.status_code}")
            time.sleep(wait)
            continue
        if r.status_code != 200:
            raise AynaError(f"API HTTP {r.status_code}")
        return r.json()


def api_entries(cl, base: str = API) -> list[str]:
    """API'den tüm kayıtlar (sayfalanmış). Liste eksik kalırsa hata verir (aynalara geçilsin)."""
    out: dict[str, None] = {}
    total = 0
    started = time.monotonic()
    for page in range(1, MAX_PAGES + 1):
        if time.monotonic() - started > API_BUDGET_S:
            raise AynaError(f"API süre aşımı ({len(out)}/{total} kayıt)")
        data = _api_page(cl, base, page)
        models = data.get("models")
        if not isinstance(models, list) or "totalCount" not in data:
            raise AynaError("API beklenmeyen yanıt biçimi")
        total = int(data.get("totalCount") or 0)
        before = len(out)
        for e in parse_models(models):
            out.setdefault(e, None)
        if not models or len(out) == before or page >= int(data.get("pageCount") or 0):
            break
    if total and len(out) < total * API_MIN_RATIO:
        raise AynaError(f"API listesi eksik ({len(out)}/{total} kayıt)")
    return list(out)


def mirror_entries(cl, sources=None) -> tuple[list[str], str]:
    """Açık aynaları indirip birleştirir. (satırlar, kaynak adı)"""
    sources = FALLBACKS if sources is None else sources
    out: dict[str, None] = {}
    used = []
    for name, urls in sources:
        got = False
        for url in urls:
            try:
                r = cl.get(url, follow_redirects=True)
            except httpx.HTTPError:
                continue
            if r.status_code != 200 or len(r.content) < MIN_FILE_BYTES:
                continue
            for line in r.text.splitlines():
                s = norm(line)
                if s and not s.startswith("#"):
                    out.setdefault(s, None)
            got = True
        if got:
            used.append(name)
    if not out:
        raise AynaError("ayna kaynaklarından hiçbiri okunamadı")
    return list(out), "+".join(used)


def render(entries: list[str], source: str) -> str:
    # Tarih bilerek yazılmaz: veri değişmediyse dosya da değişmesin (her saat boş commit olmasın).
    lines = [f"# USOM zararlı bağlantı listesi — tools/usom_ayna.py",
             f"# kaynak: {source} | kayıt: {len(entries)}"]
    lines += sorted(entries)
    return "\n".join(lines) + "\n"


def previous_count(state_path: Path | None, out_path: Path | None = None) -> int:
    """Önceki kayıt sayısı: durum dosyasından, yoksa yayımlanmış listenin kendisinden.

    Durum dosyası depoya yazılmaz (zaman damgası taşır); bu yüzden ikinci yol gereklidir.
    """
    if state_path and state_path.is_file():
        try:
            n = int(json.loads(state_path.read_text(encoding="utf-8")).get("count") or 0)
            if n:
                return n
        except (ValueError, OSError):
            pass
    if out_path and out_path.is_file():
        try:
            with out_path.open(encoding="utf-8", errors="replace") as fh:
                return sum(1 for line in fh if line.strip() and not line.startswith("#"))
        except OSError:
            return 0
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="USOM listesini tek dosyada yayımlar")
    ap.add_argument("--out", default="usom/url-list.txt")
    ap.add_argument("--state", default="usom/state.json")
    ap.add_argument("--base", default=API)
    ap.add_argument("--no-fallback", action="store_true", help="API'ye ulaşılamazsa hata ver")
    ap.add_argument("--force", action="store_true", help="küçülme denetimini atla")
    args = ap.parse_args(argv)

    started = time.monotonic()
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    source, entries, notes = "", [], []
    with httpx.Client(timeout=httpx.Timeout(60, connect=15), headers={"User-Agent": UA},
                      follow_redirects=False) as cl:
        try:
            entries = api_entries(cl, args.base)
            source = "api"
        except (AynaError, httpx.HTTPError, ValueError) as e:
            notes.append(f"api: {type(e).__name__}: {e}"[:200])
            if args.no_fallback:
                print("HATA: " + "; ".join(notes), file=sys.stderr)
                return 1
            try:
                with httpx.Client(timeout=httpx.Timeout(90, connect=20), headers={"User-Agent": UA},
                          follow_redirects=True) as cl2:
                    entries, source = mirror_entries(cl2)
                source = "ayna:" + source
            except (AynaError, httpx.HTTPError, ValueError) as e2:
                notes.append(f"ayna: {type(e2).__name__}: {e2}"[:200])
                print("HATA: " + "; ".join(notes), file=sys.stderr)
                return 1

    if len(entries) < MIN_ENTRIES:
        print(f"HATA: liste eksik ({len(entries)} kayıt, en az {MIN_ENTRIES} bekleniyor)", file=sys.stderr)
        return 1
    prev = previous_count(Path(args.state) if args.state else None, Path(args.out))
    if prev and len(entries) < prev * SHRINK_LIMIT and not args.force:
        print(f"HATA: liste küçüldü ({prev} -> {len(entries)}); --force ile zorlanabilir", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(entries, source), encoding="utf-8")
    state = {"count": len(entries), "source": source, "at": at,
             "seconds": round(time.monotonic() - started, 1), "notes": notes}
    Path(args.state).parent.mkdir(parents=True, exist_ok=True)
    Path(args.state).write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(entries)} kayıt yazıldı -> {out} (kaynak: {source}, {state['seconds']} sn)")
    for n in notes:
        print("  not:", n, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
