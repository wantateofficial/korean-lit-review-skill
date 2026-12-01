#!/usr/bin/env python3
"""
korean-research MCP server
KCI(한국학술지인용색인) + RISS(학위·국내학술논문) + Google Scholar(실패 시 OpenAlex) 선행연구 통합 검색.

- 외부 패키지 없이 Python 3.9+ 표준 라이브러리만 사용합니다.
- MCP stdio 방식(JSON-RPC, 줄 단위)으로 Claude Desktop / Claude Code에 연결합니다.

환경 변수
  KCI_API_KEY       (필수) KCI Open API 인증키
  SERPAPI_KEY       (선택) 있으면 Google Scholar 결과를 SerpAPI로 정확히 가져옴
  OPENALEX_API_KEY  (선택) OpenAlex 무료 키(하루 사용량 여유)
  OPENALEX_MAILTO   (선택) OpenAlex에 알릴 연락 이메일
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SERVER_NAME = "korean-research"
SERVER_VERSION = "1.2.0"
PROTOCOL_VERSION = "2024-11-05"

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
KCI_BASE = "https://open.kci.go.kr/po/openapi/openApiSearch.kci"
RISS_BASE = "https://www.riss.kr/search/Search.do"
OPENALEX_BASE = "https://api.openalex.org/works"
ABSTRACT_MAX = 700

_last_riss_call = [0.0]


# ---------------------------------------------------------------- HTTP utils
def http_get(url, timeout=25, headers=None):
    h = {"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        charset = r.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def strip_tags(s):
    if s is None:
        return ""
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def clip(s, n=ABSTRACT_MAX):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + "…"


def norm_title(t):
    return re.sub(r"[\W_]+", "", (t or "").lower())


def dedup_key(t):
    main = re.split(r"\s*[:―–]\s*|\s+-\s*|\s*-\s+", t or "")[0]
    k = norm_title(main)
    return k if len(k) >= 8 else norm_title(t)


def year_ok(y, y_from, y_to):
    try:
        y = int(str(y)[:4])
    except (TypeError, ValueError):
        return True
    if y_from and y < int(y_from):
        return False
    if y_to and y > int(y_to):
        return False
    return True


# ---------------------------------------------------------------- KCI
def _kci_key():
    key = os.environ.get("KCI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("KCI_API_KEY 환경 변수가 없습니다. MCP 설정의 env에 KCI 인증키를 넣어 주세요.")
    return key


def _kci_call(params):
    params = dict(params)
    params["key"] = _kci_key()
    url = KCI_BASE + "?" + urllib.parse.urlencode(params)
    text = http_get(url)
    root = ET.fromstring(text.encode("utf-8"))
    err = root.find(".//error")
    if err is None:
        err = root.find(".//message")
    if root.find(".//outputData") is None and err is not None:
        raise RuntimeError("KCI 오류: " + (err.text or "").strip())
    return root


def _t(el, path):
    x = el.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


def _kci_record(rec):
    ji = rec.find("journalInfo")
    ai = rec.find("articleInfo")
    titles = {t.get("lang"): (t.text or "").strip() for t in ai.findall("title-group/article-title")}
    abstracts = {a.get("lang"): (a.text or "").strip() for a in ai.findall("abstract-group/abstract")}
    authors = []
    for a in ai.findall("author-group/author"):
        nm = _t(a, "name")
        if nm:
            inst = _t(a, "institution")
            authors.append("%s(%s)" % (nm, inst) if inst else nm)
        elif (a.text or "").strip():
            authors.append(a.text.strip())
    cc = ai.find("citation-count")
    keywords = [(k.text or "").strip() for k in ai.findall("keyword-group/keyword") if k.text]
    return {
        "source": "KCI",
        "id": ai.get("article-id"),
        "title": titles.get("original") or titles.get("foreign") or titles.get("english", ""),
        "title_en": titles.get("english", ""),
        "authors": authors,
        "year": _t(ji, "pub-year"),
        "venue": _t(ji, "journal-name"),
        "publisher": _t(ji, "publisher-name"),
        "volume_issue": "/".join(x for x in [_t(ji, "volume"), _t(ji, "issue")] if x),
        "pages": "-".join(x for x in [_t(ai, "fpage"), _t(ai, "lpage")] if x),
        "field": _t(ai, "article-categories"),
        "citations": int(cc.get("kci") or 0) if cc is not None else None,
        "keywords": keywords,
        "abstract": clip(abstracts.get("original") or abstracts.get("english", "")),
        "doi": _t(ai, "doi"),
        "url": _t(ai, "url"),
    }


def kci_search(query, field="keyword", year_from=None, year_to=None, sort="relevance", limit=20, page=1):
    field_map = {"keyword": "keyword", "title": "title", "author": "author", "abstract": "abstract",
                 "journal": "journal", "affiliation": "affiliation"}
    p = {"apiCode": "articleSearch", field_map.get(field, "keyword"): query,
         "page": int(page), "displayCount": max(1, min(int(limit), 100))}
    if year_from:
        p["dateFrom"] = "%04d01" % int(year_from)
    if year_to:
        p["dateTo"] = "%04d12" % int(year_to)
    if sort == "year":
        p["sortNm"], p["sortDir"] = "pubiYr", "desc"
    elif sort == "title":
        p["sortNm"], p["sortDir"] = "title", "asc"
    root = _kci_call(p)
    total = _t(root, ".//result/total")
    items = [_kci_record(r) for r in root.findall(".//record")][:max(1, min(int(limit), 100))]
    return {"source": "KCI", "query": query, "total": int(total or 0), "returned": len(items), "items": items}


def kci_article_detail(article_id, max_references=60):
    root = _kci_call({"apiCode": "articleDetail", "id": article_id})
    rec = root.find(".//record")
    if rec is None:
        return {"error": "논문을 찾지 못했습니다: " + article_id}
    out = _kci_record(rec)
    ai = rec.find("articleInfo")
    out["abstract"] = clip(" ".join((a.text or "").strip() for a in ai.findall("abstract-group/abstract")), 2500)
    refs = []
    for r in rec.findall(".//referenceInfo/reference"):
        refs.append({
            "kci_article_id": r.get("arti-id") or None,
            "type": r.get("type-name"),
            "title": _t(r, "title"),
            "author": _t(r, "author"),
            "year": _t(r, "pubi-year"),
            "venue": _t(r, "journal-name") or _t(r, "pubilisher"),
        })
    out["reference_count"] = len(refs)
    out["references"] = refs[:max_references]
    return out


# ---------------------------------------------------------------- RISS (공개 검색 화면)
RISS_COLS = {"thesis": "bib_t", "domestic": "re_a_kor"}


RISS_MIN_INTERVAL = float(os.environ.get("RISS_MIN_INTERVAL", "10"))  # riss.kr robots.txt: Crawl-delay 10


def _riss_throttle():
    wait = RISS_MIN_INTERVAL - (time.time() - _last_riss_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_riss_call[0] = time.time()


def _riss_one(query, kind, year_from, year_to, sort, limit, page):
    col = RISS_COLS[kind]
    size = max(1, min(int(limit), 100))
    p = {"isDetailSearch": "N", "searchGubun": "true", "viewYn": "OP", "query": query,
         "colName": col, "pageScale": size, "iStartCount": (int(page) - 1) * size}
    if year_from:
        p["p_year1"] = int(year_from)
    if year_to:
        p["p_year2"] = int(year_to)
    if sort == "year":
        p["strSort"], p["order"] = "DATE", "/DESC"
    _riss_throttle()
    h = http_get(RISS_BASE + "?" + urllib.parse.urlencode(p))
    m = re.search(r'num">([\d,]+)</span>', h)
    total = int(m.group(1).replace(",", "")) if m else 0
    start = h.find("srchResultListW")
    body = h[start:] if start >= 0 else ""
    chunks = re.split(r'<input name="p_control_no"', body)[1:]
    items = []
    for c in chunks:
        tm = re.search(r'<p class="title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', c, re.S)
        if not tm:
            continue
        href = html.unescape(tm.group(1))
        href = re.sub(r"&keyword=[^&]*", "", href)
        etc_m = re.search(r'<p class="etc">(.*?)</p>', c, re.S)
        etc = etc_m.group(1) if etc_m else ""
        writer = strip_tags(" ".join(re.findall(r'<span class="writer">(.*?)</span>\s*(?=<span)', etc, re.S)))
        assigned = strip_tags(" ".join(re.findall(r'<span class="assigned">(.*?)</span>\s*(?=<span|$)', etc, re.S)))
        parts = []
        for x in re.split(r"\s*,\s*", assigned):
            if x and x not in parts:
                parts.append(x)
        assigned = ", ".join(parts)
        rest = re.sub(r'<span class="(writer|assigned)">.*?</a></span>', "", etc, flags=re.S)
        plain = [strip_tags(x) for x in re.findall(r"<span[^>]*>(.*?)</span>\s*(?=<span|$)", rest, re.S)]
        plain = [x for x in plain if x]
        year = next((x for x in plain if re.fullmatch(r"\d{4}", x)), "")
        others = [x for x in plain if x != year]
        ab = re.search(r'<p class="preAbstract">(.*?)</p>', c, re.S)
        item = {
            "source": "RISS-" + ("학위논문" if kind == "thesis" else "국내학술논문"),
            "title": strip_tags(tm.group(2)),
            "authors": [a.strip() for a in re.split(r"\s*;\s*|\s{2,}", writer) if a.strip()] if writer else [],
            "year": year,
            "venue": assigned if kind == "thesis" else (others[0] if others else assigned),
            "publisher": assigned,
            "degree_or_issue": " ".join(others[:2]) if kind == "thesis" else " ".join(others[1:2]),
            "abstract": clip(strip_tags(ab.group(1))) if ab else "",
            "url": "https://www.riss.kr" + href if href.startswith("/") else href,
        }
        items.append(item)
        if len(items) >= size:
            break
    return {"source": "RISS-" + kind, "total": total, "returned": len(items), "items": items}


def riss_search(query, kind="all", year_from=None, year_to=None, sort="relevance", limit=20, page=1):
    kinds = ["thesis", "domestic"] if kind == "all" else [kind]
    out = {"source": "RISS", "query": query, "results": {}}
    for k in kinds:
        try:
            out["results"][k] = _riss_one(query, k, year_from, year_to, sort, limit, page)
        except Exception as e:  # noqa
            out["results"][k] = {"error": "RISS 검색 실패: %s" % e}
    return out


# ---------------------------------------------------------------- Google Scholar / OpenAlex
def _openalex(query, year_from, year_to, sort, limit, page):
    p = {"per-page": max(1, min(int(limit), 100)), "page": int(page),
         "select": "id,title,publication_year,cited_by_count,doi,authorships,primary_location,abstract_inverted_index,type"}
    flt = ["title_and_abstract.search:" + query.replace(",", " ")]
    if year_from or year_to:
        flt.append("publication_year:%s-%s" % (year_from or "", year_to or ""))
    if flt:
        p["filter"] = ",".join(flt)
    if sort == "citations":
        p["sort"] = "cited_by_count:desc"
    elif sort == "year":
        p["sort"] = "publication_date:desc"
    if os.environ.get("OPENALEX_API_KEY"):
        p["api_key"] = os.environ["OPENALEX_API_KEY"]
    if os.environ.get("OPENALEX_MAILTO"):
        p["mailto"] = os.environ["OPENALEX_MAILTO"]
    data = json.loads(http_get(OPENALEX_BASE + "?" + urllib.parse.urlencode(p)))
    items = []
    for w in data.get("results", []):
        inv = w.get("abstract_inverted_index") or {}
        abstract = ""
        if inv:
            pos = {}
            for word, idxs in inv.items():
                for i in idxs:
                    pos[i] = word
            abstract = " ".join(pos[i] for i in sorted(pos))
        loc = (w.get("primary_location") or {}).get("source") or {}
        items.append({
            "source": "OpenAlex",
            "id": (w.get("id") or "").rsplit("/", 1)[-1],
            "title": w.get("title") or "",
            "authors": [((a.get("author") or {}).get("display_name") or "") for a in (w.get("authorships") or [])][:8],
            "year": w.get("publication_year"),
            "venue": loc.get("display_name") or "",
            "type": w.get("type"),
            "citations": w.get("cited_by_count"),
            "abstract": clip(abstract),
            "doi": w.get("doi") or "",
            "url": w.get("doi") or w.get("id") or "",
        })
    return {"total": (data.get("meta") or {}).get("count"), "returned": len(items), "items": items}


def _crossref(query, year_from, year_to, limit, page):
    n = max(1, min(int(limit), 100))
    p = {"query.bibliographic": query, "rows": n, "offset": (int(page) - 1) * n,
         "select": "DOI,title,author,issued,container-title,is-referenced-by-count,abstract,type"}
    flt = []
    if year_from:
        flt.append("from-pub-date:%d" % int(year_from))
    if year_to:
        flt.append("until-pub-date:%d" % int(year_to))
    if flt:
        p["filter"] = ",".join(flt)
    data = json.loads(http_get("https://api.crossref.org/works?" + urllib.parse.urlencode(p)))
    msg = data.get("message") or {}
    items = []
    for w in msg.get("items", []):
        parts = ((w.get("issued") or {}).get("date-parts") or [[None]])[0]
        doi = w.get("DOI") or ""
        items.append({
            "source": "Crossref",
            "title": strip_tags((w.get("title") or [""])[0]),
            "authors": [" ".join(x for x in [a.get("given"), a.get("family")] if x) for a in (w.get("author") or [])][:8],
            "year": parts[0] if parts else None,
            "venue": (w.get("container-title") or [""])[0],
            "type": w.get("type"),
            "citations": w.get("is-referenced-by-count"),
            "abstract": clip(strip_tags(w.get("abstract") or "")),
            "doi": doi,
            "url": "https://doi.org/" + doi if doi else "",
        })
    return {"total": msg.get("total-results"), "returned": len(items), "items": items}


def _scholar_serpapi(query, year_from, year_to, limit, page):
    p = {"engine": "google_scholar", "q": query, "api_key": os.environ["SERPAPI_KEY"], "hl": "ko",
         "num": max(1, min(int(limit), 20)), "start": (int(page) - 1) * max(1, min(int(limit), 20))}
    if year_from:
        p["as_ylo"] = int(year_from)
    if year_to:
        p["as_yhi"] = int(year_to)
    data = json.loads(http_get("https://serpapi.com/search.json?" + urllib.parse.urlencode(p), timeout=40))
    items = []
    for r in data.get("organic_results", []):
        pub = r.get("publication_info") or {}
        ym = re.search(r"(19|20)\d{2}", pub.get("summary", ""))
        items.append({
            "source": "GoogleScholar",
            "title": r.get("title", ""),
            "authors": [a.get("name", "") for a in pub.get("authors", [])] or [pub.get("summary", "")],
            "year": ym.group(0) if ym else "",
            "venue": pub.get("summary", ""),
            "citations": ((r.get("inline_links") or {}).get("cited_by") or {}).get("total"),
            "abstract": clip(r.get("snippet", "")),
            "url": r.get("link", ""),
        })
    total = (data.get("search_information") or {}).get("total_results")
    return {"total": total, "returned": len(items), "items": items}


def _scholar_direct(query, year_from, year_to, limit):
    p = {"q": query, "hl": "ko", "num": max(1, min(int(limit), 20))}
    if year_from:
        p["as_ylo"] = int(year_from)
    if year_to:
        p["as_yhi"] = int(year_to)
    h = http_get("https://scholar.google.com/scholar?" + urllib.parse.urlencode(p))
    if 'class="gs_rt"' not in h:
        return None  # 봇 확인 화면 등으로 막힘
    items = []
    for block in re.split(r'<div class="gs_r gs_or gs_scl"', h)[1:]:
        tm = re.search(r'<h3 class="gs_rt"[^>]*>(.*?)</h3>', block, re.S)
        if not tm:
            continue
        lm = re.search(r'href="([^"]+)"', tm.group(1))
        meta = strip_tags((re.search(r'<div class="gs_a">(.*?)</div>', block, re.S) or [None, ""])[1])
        snip = strip_tags((re.search(r'<div class="gs_rs">(.*?)</div>', block, re.S) or [None, ""])[1])
        cm = re.search(r">(?:Cited by|인용횟수:?)\s*(\d+)<", block)
        ym = re.search(r"(19|20)\d{2}", meta)
        items.append({
            "source": "GoogleScholar",
            "title": re.sub(r"^\[[^\]]+\]\s*", "", strip_tags(tm.group(1))),
            "authors": [meta.split(" - ")[0]] if meta else [],
            "year": ym.group(0) if ym else "",
            "venue": meta,
            "citations": int(cm.group(1)) if cm else None,
            "abstract": clip(snip),
            "url": html.unescape(lm.group(1)) if lm else "",
        })
    return {"total": None, "returned": len(items), "items": items}


def scholar_search(query, year_from=None, year_to=None, sort="relevance", limit=20, page=1):
    gs_link = "https://scholar.google.com/scholar?" + urllib.parse.urlencode(
        {k: v for k, v in {"q": query, "as_ylo": year_from, "as_yhi": year_to}.items() if v})
    notes = []
    if os.environ.get("SERPAPI_KEY"):
        try:
            r = _scholar_serpapi(query, year_from, year_to, limit, page)
            r.update({"source": "GoogleScholar(SerpAPI)", "query": query, "scholar_link": gs_link})
            return r
        except Exception as e:  # noqa
            notes.append("SerpAPI 실패: %s" % e)
    if os.environ.get("SCHOLAR_DIRECT") == "1" and int(page) == 1:
        # Google Scholar robots.txt는 /scholar 자동 접근을 금지합니다. 직접 책임지고 켤 때만 시도합니다.
        try:
            r = _scholar_direct(query, year_from, year_to, limit)
            if r and r["items"]:
                r.update({"source": "GoogleScholar", "query": query, "scholar_link": gs_link})
                return r
            notes.append("Google Scholar가 자동 접근을 막아 OpenAlex로 대체했습니다.")
        except Exception as e:  # noqa
            notes.append("Google Scholar 접속 실패(%s), OpenAlex로 대체했습니다." % e)
    elif not os.environ.get("SERPAPI_KEY"):
        notes.append("Google Scholar는 자동 검색을 허용하지 않아 무료 학술 DB(OpenAlex, 막히면 Crossref)로 찾았습니다. scholar_link로 직접 확인할 수 있습니다.")
    try:
        r = _openalex(query, year_from, year_to, sort, limit, page)
        r.update({"source": "OpenAlex(Google Scholar 대체)", "query": query, "scholar_link": gs_link, "notes": notes})
        return r
    except Exception as e:  # noqa
        notes.append("OpenAlex 실패(%s). 무료 사용량이 다 찼다면 OPENALEX_API_KEY(무료)를 넣으세요. Crossref로 대체했습니다." % e)
    r = _crossref(query, year_from, year_to, limit, page)
    r.update({"source": "Crossref(Google Scholar 대체)", "query": query, "scholar_link": gs_link, "notes": notes})
    return r


# ---------------------------------------------------------------- 통합 검색
def search_all(query, query_en=None, year_from=None, year_to=None, per_source=15):
    per = max(1, min(int(per_source), 50))
    merged, seen, summary = [], {}, {}

    def add(items, label):
        n = 0
        for it in items:
            if not year_ok(it.get("year"), year_from, year_to):
                continue
            k = dedup_key(it.get("title"))
            if not k:
                continue
            if k in seen:
                prev = merged[seen[k]]
                prev.setdefault("also_in", [])
                if it["source"] not in prev["also_in"] and it["source"] != prev["source"]:
                    prev["also_in"].append(it["source"])
                continue
            seen[k] = len(merged)
            merged.append(it)
            n += 1
        summary[label] = n

    try:
        r = kci_search(query, "keyword", year_from, year_to, "relevance", per)
        summary["KCI_total"] = r["total"]
        add(r["items"], "KCI")
    except Exception as e:  # noqa
        summary["KCI_error"] = str(e)
    r = riss_search(query, "all", year_from, year_to, "relevance", per)
    for k, v in r["results"].items():
        if "error" in v:
            summary["RISS_%s_error" % k] = v["error"]
        else:
            summary["RISS_%s_total" % k] = v["total"]
            add(v["items"], "RISS_" + k)
    try:
        r = scholar_search(query_en or query, year_from, year_to, "relevance", per)
        summary["international_source"] = r["source"]
        if r.get("notes"):
            summary["international_notes"] = r["notes"]
        summary["scholar_link"] = r.get("scholar_link")
        add(r["items"], "international")
    except Exception as e:  # noqa
        summary["international_error"] = str(e)
    return {"query": query, "query_en": query_en, "year_from": year_from, "year_to": year_to,
            "summary": summary, "count": len(merged), "items": merged}


# ---------------------------------------------------------------- MCP plumbing
YEAR_PROPS = {
    "year_from": {"type": "integer", "description": "검색 시작 연도 (예: 2015)"},
    "year_to": {"type": "integer", "description": "검색 끝 연도 (예: 2025)"},
}
TOOLS = [
    {
        "name": "search_all",
        "description": "선행연구 통합 검색. KCI(국내 등재 학술지) + RISS(학위논문·국내학술논문) + Google Scholar(막히면 OpenAlex)를 한 번에 검색하고 제목 기준으로 중복을 합칩니다. 해외 검색은 query_en(영어 검색어)을 주면 더 정확합니다.",
        "inputSchema": {"type": "object", "properties": dict({
            "query": {"type": "string", "description": "한국어 검색어"},
            "query_en": {"type": "string", "description": "해외 검색용 영어 검색어 (선택)"},
            "per_source": {"type": "integer", "description": "출처별 가져올 개수 (기본 15, 최대 50)"},
        }, **YEAR_PROPS), "required": ["query"]},
    },
    {
        "name": "kci_search",
        "description": "KCI Open API 논문 검색. 초록, KCI 피인용 수, 학술지, KCI 링크를 돌려줍니다.",
        "inputSchema": {"type": "object", "properties": dict({
            "query": {"type": "string"},
            "field": {"type": "string", "enum": ["keyword", "title", "author", "abstract", "journal", "affiliation"],
                      "description": "검색 대상 (기본 keyword)"},
            "sort": {"type": "string", "enum": ["relevance", "year", "title"]},
            "limit": {"type": "integer", "description": "최대 100 (기본 20)"},
            "page": {"type": "integer"},
        }, **YEAR_PROPS), "required": ["query"]},
    },
    {
        "name": "kci_article_detail",
        "description": "KCI 논문 상세: 전체 초록, 키워드, 참고문헌 목록. 참고문헌의 kci_article_id로 다시 상세를 불러 선행연구를 거슬러 올라갈 수 있습니다(스노볼링).",
        "inputSchema": {"type": "object", "properties": {
            "article_id": {"type": "string", "description": "KCI 논문 ID (예: ART002886963)"},
            "max_references": {"type": "integer", "description": "돌려줄 참고문헌 최대 개수 (기본 60)"},
        }, "required": ["article_id"]},
    },
    {
        "name": "riss_search",
        "description": "RISS 검색(공개 검색 화면 기반, riss.kr 규칙에 따라 요청 사이 10초 대기). 학위논문(석·박사)과 국내학술논문을 찾습니다. KCI에 없는 학위논문을 찾을 때 필수.",
        "inputSchema": {"type": "object", "properties": dict({
            "query": {"type": "string"},
            "kind": {"type": "string", "enum": ["all", "thesis", "domestic"], "description": "all=둘 다, thesis=학위논문, domestic=국내학술논문"},
            "sort": {"type": "string", "enum": ["relevance", "year"]},
            "limit": {"type": "integer", "description": "최대 100 (기본 20)"},
            "page": {"type": "integer"},
        }, **YEAR_PROPS), "required": ["query"]},
    },
    {
        "name": "scholar_search",
        "description": "해외·국제 선행연구 검색. SERPAPI_KEY가 있으면 Google Scholar 결과, 없으면 OpenAlex(무료 학술 DB)로 찾고 Google Scholar 검색 링크를 함께 줍니다. 영어 검색어 권장.",
        "inputSchema": {"type": "object", "properties": dict({
            "query": {"type": "string"},
            "sort": {"type": "string", "enum": ["relevance", "citations", "year"], "description": "citations/year는 OpenAlex일 때만 적용"},
            "limit": {"type": "integer", "description": "최대 100 (Scholar는 20)"},
            "page": {"type": "integer"},
        }, **YEAR_PROPS), "required": ["query"]},
    },
]

DISPATCH = {
    "search_all": lambda a: search_all(a["query"], a.get("query_en"), a.get("year_from"), a.get("year_to"), a.get("per_source", 15)),
    "kci_search": lambda a: kci_search(a["query"], a.get("field", "keyword"), a.get("year_from"), a.get("year_to"),
                                       a.get("sort", "relevance"), a.get("limit", 20), a.get("page", 1)),
    "kci_article_detail": lambda a: kci_article_detail(a["article_id"], a.get("max_references", 60)),
    "riss_search": lambda a: riss_search(a["query"], a.get("kind", "all"), a.get("year_from"), a.get("year_to"),
                                         a.get("sort", "relevance"), a.get("limit", 20), a.get("page", 1)),
    "scholar_search": lambda a: scholar_search(a["query"], a.get("year_from"), a.get("year_to"),
                                               a.get("sort", "relevance"), a.get("limit", 20), a.get("page", 1)),
}


def send(msg):
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(req):
    method, rid = req.get("method"), req.get("id")
    if rid is None:  # notification
        return
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": (req.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": "한국어 선행연구 검색 도구입니다. 넓게 찾을 땐 search_all, 핵심 논문의 참고문헌은 kci_article_detail, 학위논문은 riss_search를 쓰세요. 결과물에 KCI 데이터를 썼다면 'KCI(한국학술지인용색인) 데이터 활용'을 밝혀야 합니다.",
        }})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = req.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in DISPATCH:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "알 수 없는 도구: %s" % name}})
            return
        try:
            result = DISPATCH[name](args)
            text = json.dumps(result, ensure_ascii=False, indent=1)
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
        except Exception as e:  # noqa
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "%s 실행 오류: %s" % (name, e)}], "isError": True}})
    else:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found: %s" % method}})


def _force_utf8_stdio():
    # Windows는 파이프 입출력 기본 인코딩이 cp949라 한글 JSON이 깨질 수 있어 UTF-8로 고정
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa
                pass


def main():
    _force_utf8_stdio()
    # 설치 점검: python research_mcp.py --check
    if len(sys.argv) >= 2 and sys.argv[1] == "--check":
        ok = True
        print("Python %s" % sys.version.split()[0])
        if sys.version_info < (3, 9):
            print("[실패] Python 3.9 이상이 필요합니다.")
            ok = False
        try:
            r = kci_search("신어", limit=1)
            print("[성공] KCI 연결 (검색 결과 %d건)" % r["total"])
        except Exception as e:  # noqa
            print("[실패] KCI: %s" % e)
            ok = False
        try:
            r = _openalex("Korean neologism", None, None, "relevance", 1, 1)
            print("[성공] OpenAlex 연결 (검색 결과 %s건)" % r["total"])
        except Exception as e:  # noqa
            print("[주의] OpenAlex: %s (무료 사용량 초과일 수 있음. 해외 검색은 Crossref로 대체됩니다)" % e)
            try:
                r = _crossref("Korean neologism", None, None, 1, 1)
                print("[성공] Crossref 연결 (검색 결과 %s건)" % r["total"])
            except Exception as e2:  # noqa
                print("[실패] Crossref: %s" % e2)
                ok = False
        sys.exit(0 if ok else 1)
    # 단발 호출: python research_mcp.py --call kci_search '{"query":"신어"}'
    if len(sys.argv) >= 3 and sys.argv[1] == "--call":
        fn = DISPATCH.get(sys.argv[2])
        if not fn:
            print("알 수 없는 도구: %s (가능: %s)" % (sys.argv[2], ", ".join(DISPATCH)), file=sys.stderr)
            sys.exit(2)
        args = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        print(json.dumps(fn(args), ensure_ascii=False, indent=1))
        return
    # 터미널에서 빠른 테스트: python3 research_mcp.py --test "신어" (검색어 없으면 기본 예시)
    if len(sys.argv) >= 2 and sys.argv[1] == "--test":
        q = sys.argv[2] if len(sys.argv) > 2 else "신어 형성"
        q_en = sys.argv[3] if len(sys.argv) > 3 else ("Korean neologism" if len(sys.argv) <= 2 else None)
        r = search_all(q, q_en, per_source=5)
        print(json.dumps(r["summary"], ensure_ascii=False, indent=1))
        for it in r["items"][:15]:
            print("-", it["source"], it.get("year"), it["title"][:70])
        return
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if isinstance(req, list):
            for r in req:
                handle(r)
        else:
            handle(req)


if __name__ == "__main__":
    main()
