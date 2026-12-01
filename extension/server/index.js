#!/usr/bin/env node
/*
 * korean-research MCP server (Node.js 18+, 외부 패키지 없음)
 * KCI(한국학술지인용색인) + RISS(학위·국내학술논문) + 해외 논문(OpenAlex, 선택: Google Scholar via SerpAPI)
 *
 * 환경 변수
 *   KCI_API_KEY        (필수) KCI Open API 인증키
 *   SERPAPI_KEY        (선택) Google Scholar 결과(SerpAPI)
 *   OPENALEX_API_KEY   (선택) OpenAlex 무료 키
 *   OPENALEX_MAILTO    (선택) OpenAlex 연락 이메일
 *   RISS_MIN_INTERVAL  (선택) RISS 요청 간격(초), 기본 10 (riss.kr robots.txt Crawl-delay)
 */
'use strict';

const readline = require('readline');

const SERVER_NAME = 'korean-research';
const SERVER_VERSION = '1.2.0';
const PROTOCOL_VERSION = '2024-11-05';
const UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36';
const KCI_BASE = 'https://open.kci.go.kr/po/openapi/openApiSearch.kci';
const RISS_BASE = 'https://www.riss.kr/search/Search.do';
const OPENALEX_BASE = 'https://api.openalex.org/works';
const ABSTRACT_MAX = 700;
const RISS_MIN_INTERVAL = parseFloat(process.env.RISS_MIN_INTERVAL || '10') * 1000;
let lastRissCall = 0;

// ------------------------------------------------------------ utils
const env = (k) => {
  const v = (process.env[k] || '').trim();
  return v && !v.startsWith('${') ? v : '';
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const qs = (o) => Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== '')
  .map(([k, v]) => encodeURIComponent(k) + '=' + encodeURIComponent(String(v))).join('&');
const clamp = (n, lo, hi, d) => { n = parseInt(n, 10); if (isNaN(n)) n = d; return Math.max(lo, Math.min(hi, n)); };

async function httpGet(url, timeoutMs = 25000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { headers: { 'User-Agent': UA, 'Accept-Language': 'ko-KR,ko;q=0.9,en;q=0.8' }, signal: ctrl.signal });
    const text = await r.text();
    if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + text.slice(0, 200));
    return text;
  } finally { clearTimeout(t); }
}

const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
function unescapeHtml(s) {
  return String(s || '').replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
    if (e[0] === '#') {
      const code = e[1].toLowerCase() === 'x' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
      return isNaN(code) ? m : String.fromCodePoint(code);
    }
    return ENT[e.toLowerCase()] !== undefined ? ENT[e.toLowerCase()] : m;
  });
}
const stripTags = (s) => unescapeHtml(String(s || '').replace(/<[^>]+>/g, '')).replace(/\s+/g, ' ').trim();
const clip = (s, n = ABSTRACT_MAX) => { s = String(s || '').trim(); return s.length <= n ? s : s.slice(0, n).trimEnd() + '…'; };
const normTitle = (t) => String(t || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
// 부제(" - ...", ": ...", "―...")를 뗀 본제목 기준 키. 너무 짧으면 전체 제목 사용
const dedupKey = (t) => {
  const main = String(t || '').split(/\s*[:―–]\s*|\s+-\s*|\s*-\s+/)[0];
  const k = normTitle(main);
  return k.length >= 8 ? k : normTitle(t);
};
function yearOk(y, from, to) {
  const n = parseInt(String(y || '').slice(0, 4), 10);
  if (isNaN(n)) return true;
  if (from && n < parseInt(from, 10)) return false;
  if (to && n > parseInt(to, 10)) return false;
  return true;
}

// tiny XML helpers (KCI 응답 전용)
const cdata = (s) => String(s || '').replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1').trim();
function xmlAll(xml, tag) {
  const re = new RegExp('<' + tag + '(\\s[^>]*)?(?:/>|>([\\s\\S]*?)</' + tag + '>)', 'g');
  const out = []; let m;
  while ((m = re.exec(xml))) {
    const attrs = {};
    (m[1] || '').replace(/([\w:-]+)="([^"]*)"/g, (_, k, v) => { attrs[k] = unescapeHtml(v); return ''; });
    out.push({ attrs, inner: m[2] || '' });
  }
  return out;
}
const xmlOne = (xml, tag) => { const a = xmlAll(xml, tag); return a.length ? a[0] : null; };
const xmlText = (xml, tag) => { const e = xmlOne(xml, tag); return e ? unescapeHtml(cdata(e.inner)) : ''; };

// ------------------------------------------------------------ KCI
function kciKey() {
  const k = env('KCI_API_KEY');
  if (!k) throw new Error('KCI 인증키가 설정되지 않았습니다. 확장 프로그램 설정에서 KCI API 키를 넣어 주세요.');
  return k;
}
async function kciCall(params) {
  const xml = await httpGet(KCI_BASE + '?' + qs(Object.assign({}, params, { key: kciKey() })));
  if (!/<outputData>/.test(xml)) {
    const msg = xmlText(xml, 'error') || xmlText(xml, 'message') || stripTags(xml).slice(0, 200);
    throw new Error('KCI 오류: ' + msg);
  }
  return xml;
}
function kciRecord(rec) {
  const ji = (xmlOne(rec, 'journalInfo') || {}).inner || '';
  const aiEl = xmlOne(rec, 'articleInfo') || { attrs: {}, inner: '' };
  const ai = aiEl.inner;
  const titles = {}; xmlAll(ai, 'article-title').forEach((t) => { titles[t.attrs.lang] = unescapeHtml(cdata(t.inner)); });
  const abstracts = {}; xmlAll(ai, 'abstract').forEach((t) => { abstracts[t.attrs.lang] = unescapeHtml(cdata(t.inner)); });
  const authors = xmlAll((xmlOne(ai, 'author-group') || {}).inner || '', 'author').map((a) => {
    const nm = xmlText(a.inner, 'name');
    if (nm) { const inst = xmlText(a.inner, 'institution'); return inst ? nm + '(' + inst + ')' : nm; }
    return unescapeHtml(cdata(a.inner));
  }).filter(Boolean);
  const cc = xmlOne(ai, 'citation-count');
  const keywords = xmlAll((xmlOne(ai, 'keyword-group') || {}).inner || '', 'keyword').map((k) => unescapeHtml(cdata(k.inner))).filter(Boolean);
  return {
    source: 'KCI',
    id: aiEl.attrs['article-id'],
    title: titles.original || titles.foreign || titles.english || '',
    title_en: titles.english || '',
    authors,
    year: xmlText(ji, 'pub-year'),
    venue: xmlText(ji, 'journal-name'),
    publisher: xmlText(ji, 'publisher-name'),
    volume_issue: [xmlText(ji, 'volume'), xmlText(ji, 'issue')].filter(Boolean).join('/'),
    pages: [xmlText(ai, 'fpage'), xmlText(ai, 'lpage')].filter(Boolean).join('-'),
    field: xmlText(ai, 'article-categories'),
    citations: cc ? parseInt(cc.attrs.kci || '0', 10) : null,
    keywords,
    abstract: clip(abstracts.original || abstracts.english || ''),
    doi: xmlText(ai, 'doi'),
    url: xmlText(ai, 'url'),
  };
}
async function kciSearch({ query, field = 'keyword', year_from, year_to, sort = 'relevance', limit = 20, page = 1 }) {
  const fields = ['keyword', 'title', 'author', 'abstract', 'journal', 'affiliation'];
  const n = clamp(limit, 1, 100, 20);
  const p = { apiCode: 'articleSearch', page: clamp(page, 1, 1000, 1), displayCount: n };
  p[fields.includes(field) ? field : 'keyword'] = query;
  if (year_from) p.dateFrom = String(year_from).padStart(4, '0') + '01';
  if (year_to) p.dateTo = String(year_to).padStart(4, '0') + '12';
  if (sort === 'year') { p.sortNm = 'pubiYr'; p.sortDir = 'desc'; }
  else if (sort === 'title') { p.sortNm = 'title'; p.sortDir = 'asc'; }
  const xml = await kciCall(p);
  const items = xmlAll(xml, 'record').map((r) => kciRecord(r.inner)).slice(0, n);
  return { source: 'KCI', query, total: parseInt(xmlText(xml, 'total') || '0', 10), returned: items.length, items };
}
async function kciArticleDetail({ article_id, max_references = 60 }) {
  const xml = await kciCall({ apiCode: 'articleDetail', id: article_id });
  const rec = xmlOne(xml, 'record');
  if (!rec) return { error: '논문을 찾지 못했습니다: ' + article_id };
  const out = kciRecord(rec.inner);
  const ai = (xmlOne(rec.inner, 'articleInfo') || {}).inner || '';
  out.abstract = clip(xmlAll(ai, 'abstract').map((a) => unescapeHtml(cdata(a.inner))).join(' '), 2500);
  const refs = xmlAll((xmlOne(rec.inner, 'referenceInfo') || {}).inner || '', 'reference').map((r) => ({
    kci_article_id: r.attrs['arti-id'] || null,
    type: r.attrs['type-name'],
    title: xmlText(r.inner, 'title'),
    author: xmlText(r.inner, 'author'),
    year: xmlText(r.inner, 'pubi-year'),
    venue: xmlText(r.inner, 'journal-name') || xmlText(r.inner, 'pubilisher'),
  }));
  out.reference_count = refs.length;
  out.references = refs.slice(0, clamp(max_references, 1, 500, 60));
  return out;
}

// ------------------------------------------------------------ RISS (공개 검색 화면)
const RISS_COLS = { thesis: 'bib_t', domestic: 're_a_kor' };
async function rissThrottle() {
  const wait = RISS_MIN_INTERVAL - (Date.now() - lastRissCall);
  if (wait > 0) await sleep(wait);
  lastRissCall = Date.now();
}
async function rissOne(query, kind, year_from, year_to, sort, limit, page) {
  const size = clamp(limit, 1, 100, 20);
  const p = { isDetailSearch: 'N', searchGubun: 'true', viewYn: 'OP', query, colName: RISS_COLS[kind],
    pageScale: size, iStartCount: (clamp(page, 1, 1000, 1) - 1) * size };
  if (year_from) p.p_year1 = parseInt(year_from, 10);
  if (year_to) p.p_year2 = parseInt(year_to, 10);
  if (sort === 'year') { p.strSort = 'DATE'; p.order = '/DESC'; }
  await rissThrottle();
  const h = await httpGet(RISS_BASE + '?' + qs(p));
  const tm = h.match(/num">([\d,]+)<\/span>/);
  const total = tm ? parseInt(tm[1].replace(/,/g, ''), 10) : 0;
  const start = h.indexOf('srchResultListW');
  const body = start >= 0 ? h.slice(start) : '';
  const chunks = body.split('<input name="p_control_no"').slice(1);
  const items = [];
  for (const c of chunks) {
    const t = c.match(/<p class="title">\s*<a href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/);
    if (!t) continue;
    let href = unescapeHtml(t[1]).replace(/&keyword=[^&]*/, '');
    const etcM = c.match(/<p class="etc">([\s\S]*?)<\/p>/);
    const etc = etcM ? etcM[1] : '';
    const grab = (cls) => { const out = []; const re = new RegExp('<span class="' + cls + '">([\\s\\S]*?)</span>\\s*(?=<span|$)', 'g'); let m; while ((m = re.exec(etc))) out.push(stripTags(m[1])); return out.join(' '); };
    const writer = grab('writer');
    const assignedParts = [];
    grab('assigned').split(/\s*,\s*/).forEach((x) => { if (x && !assignedParts.includes(x)) assignedParts.push(x); });
    const assigned = assignedParts.join(', ');
    const rest = etc.replace(/<span class="(writer|assigned)">[\s\S]*?<\/a><\/span>/g, '');
    const plain = []; const re2 = /<span[^>]*>([\s\S]*?)<\/span>\s*(?=<span|$)/g; let m2;
    while ((m2 = re2.exec(rest))) { const v = stripTags(m2[1]); if (v) plain.push(v); }
    const year = plain.find((x) => /^\d{4}$/.test(x)) || '';
    const others = plain.filter((x) => x !== year);
    const ab = c.match(/<p class="preAbstract">([\s\S]*?)<\/p>/);
    items.push({
      source: 'RISS-' + (kind === 'thesis' ? '학위논문' : '국내학술논문'),
      title: stripTags(t[2]),
      authors: writer ? writer.split(/\s*;\s*|\s{2,}/).map((x) => x.trim()).filter(Boolean) : [],
      year,
      venue: kind === 'thesis' ? assigned : (others[0] || assigned),
      publisher: assigned,
      degree_or_issue: kind === 'thesis' ? others.slice(0, 2).join(' ') : others.slice(1, 2).join(' '),
      abstract: ab ? clip(stripTags(ab[1])) : '',
      url: href.startsWith('/') ? 'https://www.riss.kr' + href : href,
    });
    if (items.length >= size) break;
  }
  return { source: 'RISS-' + kind, total, returned: items.length, items };
}
async function rissSearch({ query, kind = 'all', year_from, year_to, sort = 'relevance', limit = 20, page = 1 }) {
  const kinds = kind === 'all' ? ['thesis', 'domestic'] : [kind];
  const out = { source: 'RISS', query, results: {} };
  for (const k of kinds) {
    try { out.results[k] = await rissOne(query, k, year_from, year_to, sort, limit, page); }
    catch (e) { out.results[k] = { error: 'RISS 검색 실패: ' + e.message }; }
  }
  return out;
}

// ------------------------------------------------------------ 해외 (OpenAlex / SerpAPI Google Scholar)
async function openAlex(query, year_from, year_to, sort, limit, page) {
  const p = { 'per-page': clamp(limit, 1, 100, 20), page: clamp(page, 1, 1000, 1),
    select: 'id,title,publication_year,cited_by_count,doi,authorships,primary_location,abstract_inverted_index,type' };
  const flt = ['title_and_abstract.search:' + String(query).replace(/,/g, ' ')];
  if (year_from || year_to) flt.push('publication_year:' + (year_from || '') + '-' + (year_to || ''));
  p.filter = flt.join(',');
  if (sort === 'citations') p.sort = 'cited_by_count:desc';
  else if (sort === 'year') p.sort = 'publication_date:desc';
  if (env('OPENALEX_API_KEY')) p.api_key = env('OPENALEX_API_KEY');
  if (env('OPENALEX_MAILTO')) p.mailto = env('OPENALEX_MAILTO');
  const data = JSON.parse(await httpGet(OPENALEX_BASE + '?' + qs(p)));
  const items = (data.results || []).map((w) => {
    const inv = w.abstract_inverted_index || {};
    const pos = [];
    Object.entries(inv).forEach(([word, idxs]) => idxs.forEach((i) => { pos[i] = word; }));
    const src = ((w.primary_location || {}).source) || {};
    return {
      source: 'OpenAlex',
      id: String(w.id || '').split('/').pop(),
      title: w.title || '',
      authors: (w.authorships || []).map((a) => (a.author || {}).display_name || '').slice(0, 8),
      year: w.publication_year,
      venue: src.display_name || '',
      type: w.type,
      citations: w.cited_by_count,
      abstract: clip(pos.filter(Boolean).join(' ')),
      doi: w.doi || '',
      url: w.doi || w.id || '',
    };
  });
  return { total: (data.meta || {}).count, returned: items.length, items };
}
async function crossref(query, year_from, year_to, limit, page) {
  const n = clamp(limit, 1, 100, 20);
  const p = { 'query.bibliographic': query, rows: n, offset: (clamp(page, 1, 1000, 1) - 1) * n,
    select: 'DOI,title,author,issued,container-title,is-referenced-by-count,abstract,type' };
  const flt = [];
  if (year_from) flt.push('from-pub-date:' + parseInt(year_from, 10));
  if (year_to) flt.push('until-pub-date:' + parseInt(year_to, 10));
  if (flt.length) p.filter = flt.join(',');
  const data = JSON.parse(await httpGet('https://api.crossref.org/works?' + qs(p)));
  const msg = data.message || {};
  const items = (msg.items || []).map((w) => {
    const parts = (((w.issued || {})['date-parts']) || [[null]])[0] || [];
    const doi = w.DOI || '';
    return {
      source: 'Crossref',
      title: stripTags((w.title || [''])[0]),
      authors: (w.author || []).map((a) => [a.given, a.family].filter(Boolean).join(' ')).slice(0, 8),
      year: parts[0] || null,
      venue: (w['container-title'] || [''])[0],
      type: w.type,
      citations: w['is-referenced-by-count'],
      abstract: clip(stripTags(w.abstract || '')),
      doi,
      url: doi ? 'https://doi.org/' + doi : '',
    };
  });
  return { total: msg['total-results'], returned: items.length, items };
}
async function scholarSerpApi(query, year_from, year_to, limit, page) {
  const n = clamp(limit, 1, 20, 20);
  const p = { engine: 'google_scholar', q: query, api_key: env('SERPAPI_KEY'), hl: 'ko', num: n, start: (clamp(page, 1, 100, 1) - 1) * n, as_ylo: year_from, as_yhi: year_to };
  const data = JSON.parse(await httpGet('https://serpapi.com/search.json?' + qs(p), 40000));
  const items = (data.organic_results || []).map((r) => {
    const pub = r.publication_info || {};
    const ym = String(pub.summary || '').match(/(19|20)\d{2}/);
    return {
      source: 'GoogleScholar', title: r.title || '',
      authors: (pub.authors || []).map((a) => a.name) .length ? (pub.authors || []).map((a) => a.name) : [pub.summary || ''],
      year: ym ? ym[0] : '', venue: pub.summary || '',
      citations: ((r.inline_links || {}).cited_by || {}).total, abstract: clip(r.snippet || ''), url: r.link || '',
    };
  });
  return { total: (data.search_information || {}).total_results, returned: items.length, items };
}
async function scholarSearch({ query, year_from, year_to, sort = 'relevance', limit = 20, page = 1 }) {
  const gsLink = 'https://scholar.google.com/scholar?' + qs({ q: query, as_ylo: year_from, as_yhi: year_to });
  const notes = [];
  if (env('SERPAPI_KEY')) {
    try { const r = await scholarSerpApi(query, year_from, year_to, limit, page); return Object.assign(r, { source: 'GoogleScholar(SerpAPI)', query, scholar_link: gsLink }); }
    catch (e) { notes.push('SerpAPI 실패: ' + e.message); }
  } else {
    notes.push('Google Scholar는 자동 검색을 허용하지 않아 무료 학술 DB(OpenAlex, 막히면 Crossref)로 찾았습니다. scholar_link로 직접 확인할 수 있습니다.');
  }
  try {
    const r = await openAlex(query, year_from, year_to, sort, limit, page);
    return Object.assign(r, { source: 'OpenAlex(Google Scholar 대체)', query, scholar_link: gsLink, notes });
  } catch (e) {
    notes.push('OpenAlex 실패(' + e.message.slice(0, 80) + '). 무료 사용량이 다 찼다면 OPENALEX_API_KEY(무료)를 넣으세요. Crossref로 대체했습니다.');
  }
  const r = await crossref(query, year_from, year_to, limit, page);
  return Object.assign(r, { source: 'Crossref(Google Scholar 대체)', query, scholar_link: gsLink, notes });
}

// ------------------------------------------------------------ 통합 검색
async function searchAll({ query, query_en, year_from, year_to, per_source = 15 }) {
  const per = clamp(per_source, 1, 50, 15);
  const merged = []; const seen = new Map(); const summary = {};
  const add = (items, label) => {
    let n = 0;
    for (const it of items) {
      if (!yearOk(it.year, year_from, year_to)) continue;
      const k = dedupKey(it.title);
      if (!k) continue;
      if (seen.has(k)) {
        const prev = merged[seen.get(k)];
        prev.also_in = prev.also_in || [];
        if (it.source !== prev.source && !prev.also_in.includes(it.source)) prev.also_in.push(it.source);
        continue;
      }
      seen.set(k, merged.length); merged.push(it); n++;
    }
    summary[label] = n;
  };
  const [kci, riss, intl] = await Promise.allSettled([
    kciSearch({ query, field: 'keyword', year_from, year_to, limit: per }),
    rissSearch({ query, kind: 'all', year_from, year_to, limit: per }),
    scholarSearch({ query: query_en || query, year_from, year_to, limit: per }),
  ]);
  if (kci.status === 'fulfilled') { summary.KCI_total = kci.value.total; add(kci.value.items, 'KCI'); }
  else summary.KCI_error = kci.reason.message;
  if (riss.status === 'fulfilled') {
    for (const [k, v] of Object.entries(riss.value.results)) {
      if (v.error) summary['RISS_' + k + '_error'] = v.error;
      else { summary['RISS_' + k + '_total'] = v.total; add(v.items, 'RISS_' + k); }
    }
  } else summary.RISS_error = riss.reason.message;
  if (intl.status === 'fulfilled') {
    summary.international_source = intl.value.source;
    if (intl.value.notes && intl.value.notes.length) summary.international_notes = intl.value.notes;
    summary.scholar_link = intl.value.scholar_link;
    add(intl.value.items, 'international');
  } else summary.international_error = intl.reason.message;
  return { query, query_en: query_en || null, year_from: year_from || null, year_to: year_to || null, summary, count: merged.length, items: merged };
}

// ------------------------------------------------------------ MCP
const YEAR_PROPS = {
  year_from: { type: 'integer', description: '검색 시작 연도 (예: 2015)' },
  year_to: { type: 'integer', description: '검색 끝 연도 (예: 2025)' },
};
const TOOLS = [
  { name: 'search_all',
    description: '선행연구 통합 검색. KCI(국내 등재 학술지) + RISS(학위논문·국내학술논문) + 해외 논문(OpenAlex, SerpAPI 키가 있으면 Google Scholar)을 한 번에 검색하고 제목 기준으로 중복을 합칩니다. 해외 검색은 query_en(영어 검색어)을 주면 더 정확합니다. RISS 규칙 때문에 10~20초 걸립니다.',
    inputSchema: { type: 'object', properties: Object.assign({
      query: { type: 'string', description: '한국어 검색어' },
      query_en: { type: 'string', description: '해외 검색용 영어 검색어 (선택)' },
      per_source: { type: 'integer', description: '출처별 가져올 개수 (기본 15, 최대 50)' } }, YEAR_PROPS), required: ['query'] } },
  { name: 'kci_search',
    description: 'KCI Open API 논문 검색. 초록, KCI 피인용 수, 학술지, KCI 링크를 돌려줍니다.',
    inputSchema: { type: 'object', properties: Object.assign({
      query: { type: 'string' },
      field: { type: 'string', enum: ['keyword', 'title', 'author', 'abstract', 'journal', 'affiliation'], description: '검색 대상 (기본 keyword)' },
      sort: { type: 'string', enum: ['relevance', 'year', 'title'] },
      limit: { type: 'integer', description: '최대 100 (기본 20)' },
      page: { type: 'integer' } }, YEAR_PROPS), required: ['query'] } },
  { name: 'kci_article_detail',
    description: 'KCI 논문 상세: 전체 초록, 키워드, 참고문헌 목록. 참고문헌의 kci_article_id로 다시 상세를 불러 선행연구를 거슬러 올라갈 수 있습니다.',
    inputSchema: { type: 'object', properties: {
      article_id: { type: 'string', description: 'KCI 논문 ID (예: ART002886963)' },
      max_references: { type: 'integer', description: '돌려줄 참고문헌 최대 개수 (기본 60)' } }, required: ['article_id'] } },
  { name: 'riss_search',
    description: 'RISS 검색(공개 검색 화면 기반, riss.kr 규칙에 따라 요청 사이 10초 대기). 학위논문(석·박사)과 국내학술논문을 찾습니다. KCI에 없는 학위논문을 찾을 때 필수.',
    inputSchema: { type: 'object', properties: Object.assign({
      query: { type: 'string' },
      kind: { type: 'string', enum: ['all', 'thesis', 'domestic'], description: 'all=둘 다, thesis=학위논문, domestic=국내학술논문' },
      sort: { type: 'string', enum: ['relevance', 'year'] },
      limit: { type: 'integer', description: '최대 100 (기본 20)' },
      page: { type: 'integer' } }, YEAR_PROPS), required: ['query'] } },
  { name: 'scholar_search',
    description: '해외·국제 선행연구 검색. SERPAPI_KEY가 있으면 Google Scholar 결과, 없으면 OpenAlex(무료 학술 DB)로 찾고 Google Scholar 검색 링크를 함께 줍니다. 영어 검색어 권장.',
    inputSchema: { type: 'object', properties: Object.assign({
      query: { type: 'string' },
      sort: { type: 'string', enum: ['relevance', 'citations', 'year'], description: 'citations/year는 OpenAlex일 때만 적용' },
      limit: { type: 'integer', description: '최대 100 (Scholar는 20)' },
      page: { type: 'integer' } }, YEAR_PROPS), required: ['query'] } },
];
const DISPATCH = {
  search_all: searchAll,
  kci_search: kciSearch,
  kci_article_detail: kciArticleDetail,
  riss_search: rissSearch,
  scholar_search: scholarSearch,
};

const send = (msg) => process.stdout.write(JSON.stringify(msg) + '\n');

async function handle(req) {
  const { method, id } = req;
  if (id === undefined || id === null) return; // notification
  try {
    if (method === 'initialize') {
      send({ jsonrpc: '2.0', id, result: {
        protocolVersion: (req.params && req.params.protocolVersion) || PROTOCOL_VERSION,
        capabilities: { tools: {} },
        serverInfo: { name: SERVER_NAME, version: SERVER_VERSION },
        instructions: '한국어 선행연구 검색 도구입니다. 넓게 찾을 땐 search_all, 핵심 논문의 참고문헌은 kci_article_detail, 학위논문은 riss_search를 쓰세요. 결과물에 KCI 데이터를 썼다면 "KCI(한국학술지인용색인) 데이터 활용"을 밝혀야 합니다.',
      } });
    } else if (method === 'ping') {
      send({ jsonrpc: '2.0', id, result: {} });
    } else if (method === 'tools/list') {
      send({ jsonrpc: '2.0', id, result: { tools: TOOLS } });
    } else if (method === 'tools/call') {
      const name = req.params && req.params.name;
      const args = (req.params && req.params.arguments) || {};
      if (!DISPATCH[name]) { send({ jsonrpc: '2.0', id, error: { code: -32602, message: '알 수 없는 도구: ' + name } }); return; }
      try {
        const result = await DISPATCH[name](args);
        send({ jsonrpc: '2.0', id, result: { content: [{ type: 'text', text: JSON.stringify(result, null, 1) }], isError: false } });
      } catch (e) {
        send({ jsonrpc: '2.0', id, result: { content: [{ type: 'text', text: name + ' 실행 오류: ' + e.message }], isError: true } });
      }
    } else {
      send({ jsonrpc: '2.0', id, error: { code: -32601, message: 'Method not found: ' + method } });
    }
  } catch (e) {
    send({ jsonrpc: '2.0', id, error: { code: -32603, message: String(e && e.message || e) } });
  }
}

async function cliTest(q, qEn) {
  const r = await searchAll({ query: q, query_en: qEn, per_source: 5 });
  console.log(JSON.stringify(r.summary, null, 1));
  r.items.slice(0, 15).forEach((it) => console.log('-', it.source, it.year, String(it.title).slice(0, 70)));
}

if (process.argv[2] === '--call') {
  // 단발 호출: node index.js --call <tool> '<json args>'
  const fn = DISPATCH[process.argv[3]];
  if (!fn) { console.error('알 수 없는 도구: ' + process.argv[3] + ' (가능: ' + Object.keys(DISPATCH).join(', ') + ')'); process.exit(2); }
  let args = {};
  try { args = JSON.parse(process.argv[4] || '{}'); } catch (e) { console.error('JSON 인자 오류: ' + e.message); process.exit(2); }
  fn(args).then((r) => console.log(JSON.stringify(r, null, 1))).catch((e) => { console.error(e.message); process.exit(1); });
} else if (process.argv[2] === '--test') {
  cliTest(process.argv[3] || '신어', process.argv[4]).catch((e) => { console.error(e); process.exit(1); });
} else {
  const rl = readline.createInterface({ input: process.stdin, terminal: false });
  rl.on('line', (line) => {
    line = line.trim();
    if (!line) return;
    let msg;
    try { msg = JSON.parse(line); } catch (e) { return; }
    (Array.isArray(msg) ? msg : [msg]).forEach((m) => { handle(m); });
  });
  process.on('uncaughtException', (e) => { process.stderr.write('uncaught: ' + (e && e.stack || e) + '\n'); });
}
