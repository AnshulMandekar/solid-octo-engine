"""Fetchers: one function per careers system. Each returns a list of job dicts:
   {id, title, location, url, posted_at (ISO date or None), extra}
A fetcher must either return the COMPLETE current list or raise - never a partial list,
because tracker.py treats anything missing from a successful fetch as closed."""
import html
import re
import time
from datetime import datetime

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124 Safari/537.36")
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
PAUSE = 1.0  # seconds between paged requests - be polite


def _get(url, **kw):
    r = S.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r


def _clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _date(s):
    """Best-effort -> 'YYYY-MM-DD' or None."""
    if not s:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    return m.group(0) if m else None


# ---------------------------------------------------------------- Greenhouse
def greenhouse(token):
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs").json()["jobs"]
    return [{
        "id": str(j["id"]), "title": j["title"].strip(),
        "location": (j.get("location") or {}).get("name", ""),
        "url": j["absolute_url"],
        "posted_at": _date(j.get("first_published") or j.get("updated_at")),
    } for j in data]


# --------------------------------------------------------------------- Ashby
def ashby(slug):
    data = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}").json()["jobs"]
    return [{
        "id": j["id"], "title": j["title"].strip(),
        "location": j.get("location") or "",
        "url": j["jobUrl"], "posted_at": _date(j.get("publishedAt")),
    } for j in data if j.get("isListed", True)]


# ------------------------------------------------------------------- Jobvite
def jobvite(slug):
    page = _get(f"https://jobs.jobvite.com/{slug}/jobs").text
    out = []
    pat = (r'<td class="jv-job-list-name">\s*<a href="(/%s/job/(\w+))">(.*?)</a>\s*</td>\s*'
           r'<td class="jv-job-list-location">(.*?)</td>' % re.escape(slug))
    for href, jid, title, loc in re.findall(pat, page, re.S):
        out.append({"id": jid, "title": _clean(title),
                    "location": _clean(loc), "url": "https://jobs.jobvite.com" + href,
                    "posted_at": None})
    if not out:
        raise RuntimeError("Jobvite page parsed to 0 jobs (layout changed?)")
    return out


# ------------------------------------------------------ SAP SuccessFactors
def successfactors(base, site, page_size=100):
    out, start = [], 0
    while True:
        page = _get(f"{base}/{site}/search/?q=&startrow={start}").text
        rows = re.findall(r'<tr class="data-row">(.*?)</tr>', page, re.S)
        if not rows:
            break
        for row in rows:
            m = re.search(r'href="(/%s/job/[^"]+?/(\d+)/?)"[^>]*class="jobTitle-link"[^>]*>(.*?)</a>'
                          % re.escape(site), row, re.S)
            if not m:
                continue
            loc = re.search(r'class="jobLocation">\s*(.*?)\s*</span>', row, re.S)
            out.append({"id": m.group(2), "title": _clean(m.group(3)),
                        "location": _clean(loc.group(1)) if loc else "",
                        "url": base + m.group(1), "posted_at": None})
        if len(rows) < page_size:
            break
        start += page_size
        time.sleep(PAUSE)
    if not out:
        raise RuntimeError("SuccessFactors parsed to 0 jobs")
    return out


# ----------------------------------------------------------- Deloitte USI (India)
def deloitte_usi():
    base = "https://usijobs.deloitte.com/en_US/careersUSI"
    out, seen, offset, total = [], set(), 0, None
    hdr = {"X-Requested-With": "XMLHttpRequest"}
    while total is None or offset < total:
        r = S.get(f"{base}/SearchJobsAJAX?s=1&jobOffset={offset}", headers=hdr, timeout=30)
        r.raise_for_status()
        cards = re.findall(r'<article class="article--result.*?</article>', r.text, re.S)
        if not cards:
            break
        m = re.search(r'data-total="(\d+)"', r.text)
        total = int(m.group(1)) if m else offset + len(cards)
        new = 0
        for c in cards:
            m = re.search(r'href="([^"]*/JobDetail/[^"]*/(\d+))"[^>]*>(.*?)</a>', c, re.S)
            if not m or m.group(2) in seen:
                continue
            seen.add(m.group(2)); new += 1
            spans = [_clean(x) for x in re.findall(r"<span>(.*?)</span>", c, re.S)]
            entity = spans[1] if len(spans) > 1 else ""
            loc = spans[-1] if spans else ""
            if loc.lower() == "multiple locations":
                loc = "India (multiple locations)"   # this portal only lists India offices
            out.append({"id": m.group(2), "title": _clean(m.group(3)), "location": loc,
                        "url": m.group(1), "posted_at": None, "extra": entity})
        if not new:
            break
        offset += 10
        time.sleep(PAUSE)
    if not out:
        raise RuntimeError("Deloitte USI parsed to 0 jobs")
    return out


# ------------------------------------------------------------------ Michelin
INDIA_RE = re.compile(
    r"\bindia\b|,\s*in\b|bengaluru|bangalore|pune|mumbai|hyderabad|chennai|gurgaon|gurugram|noida|"
    r"delhi|kolkata|ahmedabad|jaipur|indore|kochi|coimbatore|thiruvananthapuram|trivandrum|"
    r"nagpur|chandigarh|lucknow|bhubaneswar|vadodara|surat|mysuru|mysore|nashik|navi mumbai|thane",
    re.I)


def michelin(host="https://jobs.michelin.in", max_pages=200, india_only=True):
    # The site lists Michelin's global offers (~600); we only keep the Indian ones.
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        url = f"{host}/job-offer-result-list" + (f"?page={page}" if page > 1 else "")
        text = _get(url).text
        cards = re.findall(r'<a [^>]*href="(/job-offer-result-list/[^"]+)"[^>]*class="ds__card-offer"'
                           r'.*?<h2[^>]*>(?:<!---->)?(.*?)(?:<!--]-->)?<!----></h2>(.*?)</a>', text, re.S)
        new = 0
        for href, title, rest in cards:
            slug = href.rsplit("/", 1)[-1]
            if slug in seen:
                continue
            seen.add(slug); new += 1
            pub = re.search(r"published on (\d{2}) (\d{2}) (\d{4})", rest)
            loc = _clean(m.group(1)) if (m := re.search(r'dd="([^"]+)"', rest)) else ""
            if india_only and not INDIA_RE.search(loc):
                continue
            out.append({"id": slug, "title": _clean(title), "url": host + href, "location": loc,
                        "posted_at": f"{pub.group(3)}-{pub.group(2)}-{pub.group(1)}" if pub else None})
        if not new:
            break
        time.sleep(0.4)
    if not out:
        raise RuntimeError("Michelin parsed to 0 jobs")
    return out


# ------------------------------------------------------------------- Workday
def workday(host, tenant, site, retries=2):
    """Workday's unofficial JSON endpoint. Rate-limits hard: slow, with a short back-off on 429.
    Gives up fast when blocked - hammering a blocked IP only extends the block."""
    url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    out, offset, total = [], 0, None
    while total is None or offset < total:
        for attempt in range(retries):
            r = S.post(url, json={"appliedFacets": {}, "limit": 20, "offset": offset,
                                  "searchText": ""}, timeout=30)
            if r.status_code != 429:
                break
            time.sleep(20 * (attempt + 1))
        r.raise_for_status()
        j = r.json()
        total = j.get("total", total or 0) if offset == 0 else total
        for p in j.get("jobPostings", []):
            path = p.get("externalPath", "")
            out.append({"id": path.rsplit("_", 1)[-1] if "_" in path else path,
                        "title": p.get("title", "").strip(),
                        "location": p.get("locationsText", ""),
                        "url": f"https://{host}/en-US/{site}{path}",
                        "posted_at": None, "extra": p.get("postedOn", "")})
        if not j.get("jobPostings"):
            break
        offset += 20
        time.sleep(PAUSE * 1.5)
    if not out:
        raise RuntimeError("Workday returned 0 jobs")
    return out


# ------------------------------------------------------------------ registry
# key -> (company shown in portal, fetcher, kwargs)
SOURCES = {
    "nice":         ("Nice",        greenhouse,     {"token": "nice"}),
    "miq":          ("MIQ",         greenhouse,     {"token": "miqdigital"}),
    "thoughtworks": ("Thoughtworks", ashby,         {"slug": "thoughtworks"}),
    "nutanix":      ("Nutanix",     jobvite,        {"slug": "nutanix"}),
    "nomura":       ("Nomura",      successfactors, {"base": "https://careers.nomura.com", "site": "Nomura"}),
    "deloitte":     ("Deloitte",    deloitte_usi,   {}),
    "michelin":     ("Michelin India", michelin,    {}),
    "amgen":        ("Amgen",       workday,        {"host": "amgen.wd1.myworkdayjobs.com", "tenant": "amgen", "site": "Careers"}),
    "workday":      ("Workday",     workday,        {"host": "workday.wd5.myworkdayjobs.com", "tenant": "workday", "site": "Workday"}),
}
