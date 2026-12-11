"""公司官网的招聘系统（ATS）：直接调各家公开的职位接口，不用登录、不开浏览器、不碰 LinkedIn 账号。

支持：Greenhouse、Lever、Ashby、SmartRecruiters、Workable、Breezy、BambooHR、Teamtailor、Rippling、Workday、Oracle、PageUp，
以及 Amazon 自己的招聘站（amazon.jobs，只拉澳洲）。
不支持（2026-12-11 试过）：Dayforce（403）、LiveHire、SuccessFactors、iCIMS、JobAdder、Employment Hero（没有能直接用的公开接口）。

公司名单（表 ats_boards）的来源（origin）：
  apply_url  从 SEEK / LinkedIn 帖子的官网投递链接里认出来（discover_from_postings，每次抓官网前跑）；
             Greenhouse 的短链接（grnh.se）和挂在公司自己域名下的（带 gh_jid）要发请求才认得出（resolve_greenhouse）
  probe      库里的公司名转成代号，挨个招聘系统去试（probe_companies，每次最多 PROBE_PER_RUN 家；每家只试一次，记在 ats_probes）
  search     搜索引擎找到的（手动加）
  manual     网页上手动加的公司名或链接
Workday、Oracle、PageUp 的地址没法从公司名猜，只能来自链接。

每次（run.run_ats）把启用的公司职位全拉一遍：先按职位名、地点筛（want_title、want_location，配置在 searches.toml 的 [ats]，
没写就用 DEFAULTS），新的拉 JD 后交给 Ingestor.add，和 SEEK / LinkedIn 一起去重、打分、推送。

单独运行：
  python3 ats.py list                     名单
  python3 ats.py add <链接|公司名> [来源]  加一家（来源默认 manual）
  python3 ats.py fetch <ats> <board>      拉一家，输出筛过的帖子 JSONL（不写库）
"""
import html, json, re, sys, threading, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import rules
from db import now
from seek import html_to_text

LABEL = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters", "workable": "Workable",
         "breezy": "Breezy", "bamboohr": "BambooHR", "teamtailor": "Teamtailor", "rippling": "Rippling", "workday": "Workday",
         "oracle": "Oracle", "pageup": "PageUp", "amazon": "Amazon"}
# 能按公司代号试的。Workable 不在里面：试代号的请求一多它就一直回 429（2026-12-11 实测停 20 秒也不恢复），只从链接 / 手动加
PROBE_ATS = ["greenhouse", "lever", "ashby", "smartrecruiters", "breezy", "bamboohr", "teamtailor", "rippling"]
PROBE_PER_RUN = 150   # 一家约 1.3 秒（8 个系统并发，2026-12-11 实测），150 家约 3 分钟
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# 职位名和地点的默认筛选。searches.toml 的 [ats] 里写了同名的键就用那边的。
DEFAULTS = {
    "title_patterns": [r"engineer", r"developer", r"programmer", r"\bml\b", r"\bai\b", r"machine learning", r"data scien",
                       r"architect", r"devops", r"\bsre\b", r"full.?stack", r"back.?end", r"front.?end", r"software"],
    "local_patterns": [r"melbourne", r"\bvic\b", r"victoria"],                      # 本地：直接要
    "au_patterns": [r"australia", r"\baus?\b"],                                      # 在澳洲
    "other_au_patterns": [r"sydney", r"\bnsw\b", r"brisbane", r"\bqld\b", r"queensland", r"perth", r"\bwa\b", r"western australia",
                          r"adelaide", r"\bsa\b", r"south australia", r"canberra", r"\bact\b", r"hobart", r"tasmania", r"\btas\b",
                          r"darwin", r"\bnt\b", r"gold coast", r"newcastle", r"wollongong"],   # 澳洲其他城市：只有远程才要
    "remote_region_patterns": [r"\banz\b", r"\bapac\b", r"asia.?pacific", r"oceania"],   # 远程且限这些地区也要
    # 只要发布 N 天以内的新职位（0 = 不限）。官网上常年挂着的老职位多半招满了，第一次抓一家公司时会一次进来几十条（2026-12-11 用户选的一周）
    "max_age_days": 7,
}
AU_CODES = {"au", "aus", "australia"}


# ── 通用 ──
_local = threading.local()   # _local.no_retry：试代号时被限流不等，直接当"拿不准"
RETRY_WAITS = (5, 20)        # 被限流（429）时等几秒再试；Workday 拉详情连续请求会被限（2026-12-11 CommBank）


def http(url, body=None, headers=None, raw=False, timeout=30):
    h = {"user-agent": UA, "accept": "application/json, application/xml, text/xml, */*", **(headers or {})}
    if body is not None:
        h["content-type"] = "application/json"
    waits = () if getattr(_local, "no_retry", False) else RETRY_WAITS
    for i in range(len(waits) + 1):
        req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if urllib.parse.urlparse(r.url).hostname != urllib.parse.urlparse(url).hostname:
                    raise urllib.error.HTTPError(url, 404, f"跳转到了 {r.url}", None, None)   # BambooHR 不存在的代号会跳回官网首页
                b = r.read().decode("utf-8", "replace")
            return b if raw else json.loads(b)
        except urllib.error.HTTPError as e:
            if e.code != 429 or i == len(waits):
                raise
            time.sleep(waits[i])


def utc(v):
    """各种日期写法 → UTC ISO（和 db.now() 同格式）。认不出来返回 None。"""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            d = datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
        elif re.fullmatch(r"\d{4}-\d\d-\d\d", v):
            d = datetime.fromisoformat(v).replace(tzinfo=timezone.utc)
        elif re.match(r"\d{4}-\d\d-\d\d", v):
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"[A-Za-z]+ +\d{1,2}, \d{4}", v.strip()):   # Amazon：「December  3, 2026」
            d = datetime.strptime(re.sub(r" +", " ", v.strip()), "%B %d, %Y").replace(tzinfo=timezone.utc)
        else:
            d = parsedate_to_datetime(v)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, TypeError, OverflowError):
        return None


def text(s):
    return html_to_text(html.unescape(s or "")) if s else None


def any_re(patterns, s):
    return any(re.search(p, s or "", re.I) for p in patterns)


# ── 链接 → (招聘系统, 公司代号) ──
def parse_url(u):
    """认不出来返回 None。代号格式：大多数是 slug；workday = host/tenant/site；oracle = host/site；pageup = 数字 id。"""
    try:
        x = urllib.parse.urlparse((u or "").strip())
    except ValueError:
        return None
    h = (x.hostname or "").lower()
    parts = [s for s in x.path.split("/") if s]
    q = urllib.parse.parse_qs(x.query)
    lang = lambda p: p[1:] if p and re.fullmatch(r"[a-z]{2}(-[A-Za-z]{2})?", p[0]) else p
    if h == "greenhouse.io" or h.endswith(".greenhouse.io"):
        if q.get("for"):
            return "greenhouse", q["for"][0]
        if parts and parts[0] not in ("embed", "v1"):
            return "greenhouse", parts[0]
    if h == "jobs.lever.co" and parts:
        return "lever", parts[0]
    if h == "jobs.ashbyhq.com" and parts:
        return "ashby", parts[0]
    if h in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and parts:
        return "smartrecruiters", parts[0]
    if h == "apply.workable.com" and parts and parts[0] not in ("j", "api"):
        return "workable", parts[0]
    if h == "ats.rippling.com":
        p = lang(parts)
        if p and p[0] not in ("api", "jobs"):
            return "rippling", p[0]
    if h in ("www.amazon.jobs", "amazon.jobs"):
        return "amazon", "AUS"   # 一家公司一个站，只拉澳洲
    m = re.fullmatch(r"([a-z0-9-]+)\.(breezy\.hr|bamboohr\.com|teamtailor\.com)", h)
    if m and m.group(1) not in ("www", "app", "api", "career"):
        return {"breezy.hr": "breezy", "bamboohr.com": "bamboohr", "teamtailor.com": "teamtailor"}[m.group(2)], m.group(1)
    if h.endswith(".myworkdayjobs.com"):
        p = lang(parts)
        if p and p[0] not in ("wday", "job"):
            return "workday", f"{h}/{h.split('.')[0]}/{p[0]}"
    if re.fullmatch(r"wd\d+\.myworkdaysite\.com", h):
        p = lang(parts)
        if len(p) >= 3 and p[0] == "recruiting":
            return "workday", f"{h}/{p[1]}/{p[2]}"
    if h.endswith(".oraclecloud.com") and "CandidateExperience" in parts:
        site = parts[parts.index("sites") + 1] if "sites" in parts[:-1] else "CX_1"
        return "oracle", f"{h}/{site}"
    if h.endswith("pageuppeople.com"):
        for s in parts:
            if s.isdigit():
                return "pageup", s
    return None


def gh_jid(u):
    """公司自己域名下的 Greenhouse 职位链接带 gh_jid=<职位 id>。"""
    try:
        v = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("gh_jid", [None])[0]
    except ValueError:
        return None
    return v if v and v.isdigit() else None


def needs_resolve(u):
    return (urllib.parse.urlparse(u or "").hostname or "").lower() == "grnh.se" or bool(gh_jid(u))


def _final_url(u):
    """跟完跳转后的地址（最后一跳是 404 等也返回它的地址）。限流、5xx、网络错误抛异常。"""
    req = urllib.request.Request(u, headers={"user-agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.url
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            raise
        return e.url


def resolve_greenhouse(u):
    """grnh.se 短链接、公司自己域名下带 gh_jid 的链接 → ("greenhouse", 代号)；确定认不出返回 None，拿不准抛异常。
    短链接跳到 job-boards.greenhouse.io/<代号>/… 或公司自己的域名；有 gh_jid 的，Greenhouse 的嵌入页
    embed/job_app?token=<职位 id> 会跳到带 for=<代号> 的地址（职位下架了多半也会，2026-12-11 实测 Cribl、RELEX、Telix）。"""
    if (urllib.parse.urlparse(u).hostname or "").lower() == "grnh.se":
        u = _final_url(u)
        k = parse_url(u)
        if k:
            return k
    jid = gh_jid(u)
    if not jid:
        return None
    k = parse_url(_final_url(f"https://boards.greenhouse.io/embed/job_app?token={jid}"))
    return k if k and k[0] == "greenhouse" else None


# ── 各招聘系统：board → [职位 dict]；需要单独拉 JD 的带 _detail ──
# 职位 dict：id, title, location, country, remote, url, apply_url, posted_at, description, work_type, salary, company

def fetch_greenhouse(slug):
    d = http(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    for j in d["jobs"]:
        names = [(j.get("location") or {}).get("name") or ""] + [o.get("name") or "" for o in j.get("offices") or []]
        loc = "; ".join(s for s in dict.fromkeys(names) if s)
        yield {"id": j["id"], "title": j["title"], "location": loc, "country": None, "remote": None,
               "url": j["absolute_url"], "apply_url": j["absolute_url"], "posted_at": utc(j.get("first_published") or j.get("updated_at")),
               "description": text(j.get("content")), "company": j.get("company_name")}


def fetch_lever(slug):
    for j in http(f"https://api.lever.co/v0/postings/{slug}?mode=json"):
        c = j.get("categories") or {}
        body = [j.get("descriptionPlain") or ""]
        for l in j.get("lists") or []:
            body.append(f"{l.get('text', '')}\n{text(l.get('content')) or ''}")
        body.append(j.get("additionalPlain") or "")
        sal = j.get("salaryRange") or {}
        yield {"id": j["id"], "title": j["text"], "location": "; ".join(c.get("allLocations") or [c.get("location") or ""]),
               "country": j.get("country"), "remote": (j.get("workplaceType") == "remote") or None,
               "url": j.get("hostedUrl"), "apply_url": j.get("applyUrl") or j.get("hostedUrl"), "posted_at": utc(j.get("createdAt")),
               "description": "\n\n".join(s.strip() for s in body if s.strip()) or None, "work_type": c.get("commitment"),
               "salary": f"{sal.get('currency', '')} {sal.get('min')}–{sal.get('max')} {sal.get('interval', '')}".strip() if sal.get("min") else None}


def fetch_ashby(slug):
    d = http(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    for j in d["jobs"]:
        if j.get("isListed") is False:
            continue
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        locs = [j.get("location") or ""] + [s.get("location") or "" for s in j.get("secondaryLocations") or []]
        yield {"id": j["id"], "title": j["title"], "location": "; ".join(l for l in locs if l),
               "country": addr.get("addressCountry"), "remote": bool(j.get("isRemote")) or j.get("workplaceType") == "Remote" or None,
               "url": j.get("jobUrl"), "apply_url": j.get("applyUrl") or j.get("jobUrl"), "posted_at": utc(j.get("publishedAt")),
               "description": j.get("descriptionPlain") or text(j.get("descriptionHtml")), "work_type": j.get("employmentType"),
               "salary": (j.get("compensation") or {}).get("compensationTierSummary")}


def fetch_smartrecruiters(slug):
    offset = 0
    while True:
        d = http(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}")
        for j in d["content"]:
            l = j.get("location") or {}
            yield {"id": j["id"], "title": j["name"], "location": l.get("fullLocation") or ", ".join(x for x in (l.get("city"), l.get("country")) if x),
                   "country": l.get("country"), "remote": bool(l.get("remote")) or None,
                   "url": f"https://jobs.smartrecruiters.com/{slug}/{j['id']}", "apply_url": None, "posted_at": utc(j.get("releasedDate")),
                   "work_type": (j.get("typeOfEmployment") or {}).get("label"), "company": (j.get("company") or {}).get("name"),
                   "_detail": j.get("ref")}
        offset += 100
        if offset >= d.get("totalFound", 0) or not d["content"]:
            return


def detail_smartrecruiters(j):
    d = http(j["_detail"])
    secs = (d.get("jobAd") or {}).get("sections") or {}
    parts = [f"{s.get('title') or ''}\n{text(s.get('text')) or ''}" for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
             if (s := secs.get(k)) and s.get("text")]
    j["description"] = "\n\n".join(p.strip() for p in parts) or None
    j["url"] = d.get("postingUrl") or j["url"]
    j["apply_url"] = d.get("applyUrl") or j["url"]


def fetch_workable(slug):
    d = http(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true")
    for j in d["jobs"]:
        locs = j.get("locations") or [{"city": j.get("city"), "region": j.get("state"), "country": j.get("country"), "countryCode": None}]
        yield {"id": j["shortcode"], "title": j["title"],
               "location": "; ".join(", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x) for l in locs),
               "country": next((l.get("countryCode") for l in locs if l.get("countryCode")), None) or j.get("country"),
               "remote": bool(j.get("telecommuting")) or None, "url": j.get("url"), "apply_url": j.get("application_url") or j.get("url"),
               "posted_at": utc(j.get("published_on") or j.get("created_at")), "description": text(j.get("description")),
               "work_type": j.get("employment_type"), "company": d.get("name")}


def fetch_breezy(slug):
    for j in http(f"https://{slug}.breezy.hr/json?verbose=true"):
        locs = j.get("locations") or [j.get("location") or {}]
        names = "; ".join(l.get("name") or "" for l in locs)
        yield {"id": j["id"], "title": j["name"], "location": names,
               "country": next(((l.get("country") or {}).get("id") for l in locs if l.get("country")), None),
               "remote": any(l.get("is_remote") for l in locs) or bool(re.search(r"remote|wfh", names, re.I)) or None,
               "url": j.get("url"), "apply_url": j.get("url"), "posted_at": utc(j.get("published_date")),
               "description": text(j.get("description")), "work_type": (j.get("type") or {}).get("name"),
               "salary": j.get("salary") or None, "company": (j.get("company") or {}).get("name")}


def fetch_bamboohr(slug):
    for j in http(f"https://{slug}.bamboohr.com/careers/list")["result"]:
        a, l = j.get("atsLocation") or {}, j.get("location") or {}
        loc = ", ".join(x for x in (a.get("city") or l.get("city"), a.get("state") or l.get("state"), a.get("country")) if x)
        yield {"id": j["id"], "title": j["jobOpeningName"], "location": loc, "country": a.get("country"),
               "remote": bool(j.get("isRemote")) or str(j.get("locationType")) == "1" or None,
               "url": f"https://{slug}.bamboohr.com/careers/{j['id']}", "apply_url": f"https://{slug}.bamboohr.com/careers/{j['id']}",
               "posted_at": None, "work_type": j.get("employmentStatusLabel"), "_detail": f"https://{slug}.bamboohr.com/careers/{j['id']}/detail"}


def detail_bamboohr(j):
    d = http(j["_detail"])["result"]["jobOpening"]
    j["description"] = text(d.get("description"))
    j["posted_at"] = utc(d.get("datePosted"))
    comp = d.get("compensation")
    j["salary"] = comp if isinstance(comp, str) and comp else None


TT = "{https://teamtailor.com/locations}"

def fetch_teamtailor(slug):
    ch = ET.fromstring(http(f"https://{slug}.teamtailor.com/jobs.rss", raw=True)).find("channel")
    company = ch.findtext("title")
    for it in ch.findall("item"):
        locs = [", ".join(x for x in (l.findtext(f"{TT}city"), l.findtext(f"{TT}country")) if x) for l in it.iter(f"{TT}location")]
        countries = [l.findtext(f"{TT}country") for l in it.iter(f"{TT}location") if l.findtext(f"{TT}country")]
        yield {"id": it.findtext("guid"), "title": it.findtext("title"), "location": "; ".join(locs),
               "country": countries[0] if countries else None, "remote": (it.findtext("remoteStatus") == "fully") or None,
               "url": it.findtext("link"), "apply_url": it.findtext("link"), "posted_at": utc(it.findtext("pubDate")),
               "description": text(it.findtext("description")), "company": company}


def _workday_base(board):
    host, tenant, site = board.split("/")
    return f"https://{host}/wday/cxs/{tenant}/{site}", {"origin": f"https://{host}", "referer": f"https://{host}/{site}", "accept-language": "en-US"}


def _workday_facet_values(facets, param=None):
    """facets 可能嵌套（locationMainGroup → locations）：摊平成 [(参数名, descriptor, id)]。"""
    out = []
    for f in facets or []:
        p = f.get("facetParameter") or param
        for v in f.get("values") or []:
            if "values" in v:
                out += _workday_facet_values([v], p)
            else:
                out.append((p, (v.get("descriptor") or "").strip(), v.get("id")))
    return out


def _workday_au_facet(facets):
    """只看澳洲职位的筛选条件：有「Australia」这一项（国家）就用它；没有国家、只有城市级地点的（Palo Alto），
    选所有写了 Australia / 墨尔本 / VIC 的地点。返回 {参数名: [id, …]} 或 None（没法筛，全拉）。"""
    vals = _workday_facet_values(facets)
    country = [(p, i) for p, d, i in vals if d.lower() == "australia"]
    if country:
        return {country[0][0]: [country[0][1]]}
    au = {}
    for p, d, i in vals:
        if p and "location" in p.lower() and re.search(r"australia|melbourne|\bvic\b|victoria", d, re.I):
            au.setdefault(p, []).append(i)
    return au or None


def fetch_workday(board):
    """有国家筛选时只拉澳洲的；没有就全拉（最多 1000 条）。列表里只有职位名和地点摘要，JD 和准确地点在 _detail。"""
    base, hdr = _workday_base(board)
    body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
    first = http(base + "/jobs", body, hdr)
    au = _workday_au_facet(first.get("facets"))
    if au:
        body["appliedFacets"] = au
        first = http(base + "/jobs", body, hdr)
    total, page = first.get("total") or 0, first
    while True:
        for j in page.get("jobPostings") or []:
            if not j.get("externalPath"):
                continue
            lt = j.get("locationsText") or ""
            yield {"id": j["externalPath"], "title": j.get("title"), "location": "" if re.fullmatch(r"\d+ Locations", lt) else lt,
                   "country": "AU" if au else None, "remote": None, "url": None, "apply_url": None, "posted_at": None,
                   "_age_days": _workday_age(j.get("postedOn")), "_detail": base + j["externalPath"]}
        body["offset"] += 20
        if body["offset"] >= min(total, 1000) or not page.get("jobPostings"):
            return
        time.sleep(0.3)
        page = http(base + "/jobs", body, hdr)


def _workday_age(s):
    """列表里的「Posted Today / Yesterday / 3 Days Ago / 30+ Days Ago」→ 天数；认不出 None。职位重新挂出来时会刷新，
    比详情里的 startDate 新（2026-12-11 REA：列表 Today、startDate 11 天前）。"""
    s = (s or "").lower()
    if "today" in s:
        return 0
    if "yesterday" in s:
        return 1
    m = re.search(r"(\d+)(\+)?\s*days?", s)
    return int(m.group(1)) + (1 if m.group(2) else 0) if m else None


def detail_workday(j, board):
    _, hdr = _workday_base(board)
    i = http(j["_detail"], headers=hdr)["jobPostingInfo"]
    locs = [i.get("location") or ""] + list(i.get("additionalLocations") or [])
    j["location"] = "; ".join(l for l in locs if l)
    j["country"] = ((i.get("jobRequisitionLocation") or {}).get("country") or {}).get("alpha2Code") or (i.get("country") or {}).get("descriptor") or j["country"]
    j["remote"] = bool(re.search(r"remote", j["location"] + " " + (i.get("remoteType") or ""), re.I)) or None
    j["description"] = text(i.get("jobDescription"))
    j["posted_at"] = utc(i.get("startDate"))
    j["work_type"] = i.get("timeType")
    j["url"] = j["apply_url"] = i.get("externalUrl")


def fetch_oracle(board):
    host, site = board.split("/")
    api = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    for offset in range(0, 1000, 25):   # 按发布时间倒序，最多 1000 条
        d = http(f"{api}?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=25,offset={offset},sortBy=POSTING_DATES_DESC")
        item = (d.get("items") or [{}])[0]
        reqs = item.get("requisitionList") or []
        for r in reqs:
            sec = [s.get("Name") or "" for s in r.get("secondaryLocations") or []]
            loc = "; ".join(l for l in [r.get("PrimaryLocation") or ""] + sec if l)
            yield {"id": r["Id"], "title": r.get("Title"), "location": loc, "country": r.get("PrimaryLocationCountry"),
                   "remote": bool(re.search(r"remote", r.get("WorkplaceType") or "", re.I)) or None,
                   "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r['Id']}", "apply_url": None,
                   "posted_at": utc(r.get("PostedDate")), "description": None, "_detail": True}
        if not reqs or offset + 25 >= (item.get("TotalJobsCount") or 0):
            return
        time.sleep(0.3)


def detail_oracle(j, board):
    host, site = board.split("/")
    d = http(f'https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true'
             f'&finder=ById;Id="{j["id"]}",siteNumber={site}')["items"][0]
    j["description"] = "\n\n".join(t for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")
                                   if (t := text(d.get(k)))) or None
    j["apply_url"] = j["url"]


JOB_NS = "{http://pageuppeople.com/}"

def fetch_pageup(pid):
    """RSS 没有单独的地点字段：地点一般写在标题或 JD 里，所以地点用「标题 + 类别 + JD」一起判断。"""
    ch = ET.fromstring(http(f"https://careers.pageuppeople.com/{pid}/cw/en/latest_jobs.rss", raw=True)).find("channel")
    for it in ch.findall("item"):
        desc = text(it.findtext(f"{JOB_NS}description") or it.findtext("description"))
        loc = it.findtext(f"{JOB_NS}location") or ""
        yield {"id": it.findtext(f"{JOB_NS}refNo") or it.findtext("guid"), "title": it.findtext("title"),
               "location": loc or f"{it.findtext('title')} {(desc or '')[:3000]}", "country": None, "remote": None,
               "url": it.findtext("link"), "apply_url": it.findtext("link"), "posted_at": utc(it.findtext("pubDate")), "description": desc}


def fetch_rippling(slug):
    for j in http(f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"):
        loc = (j.get("workLocation") or {}).get("label") or ""
        yield {"id": j["uuid"], "title": j["name"], "location": loc, "country": None,
               "remote": bool(re.search(r"\bremote\b", loc, re.I)) or None, "url": j.get("url"), "apply_url": j.get("url"),
               "posted_at": None, "description": None, "company": None,
               "_detail": f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs/{j['uuid']}"}


def detail_rippling(j):
    d = http(j["_detail"])
    desc = d.get("description") or {}
    j["description"] = text("\n".join(x for x in (desc.get("role"), desc.get("company")) if x)) if isinstance(desc, dict) else text(desc)
    j["location"] = "; ".join(d.get("workLocations") or []) or j["location"]
    j["remote"] = j["remote"] or bool(re.search(r"\bremote\b", j["location"], re.I)) or None
    j["posted_at"] = utc(d.get("createdOn"))
    j["work_type"] = (d.get("employmentType") or {}).get("id")
    j["company"] = d.get("companyName")


def fetch_amazon(country):
    """Amazon 自己的招聘站，按国家拉（列表里就有完整 JD）。公司名按法人换成 LinkedIn 上的写法，去重才对得上。"""
    offset, total = 0, None
    while total is None or offset < total:
        d = http(f"https://www.amazon.jobs/en/search.json?normalized_country_code%5B%5D={country}&result_limit=100&offset={offset}&sort=recent")
        total, jobs = d.get("hits") or 0, d.get("jobs") or []
        for j in jobs:
            entity = j.get("company_name") or ""
            desc = "\n".join(x for x in (j.get("description"), j.get("basic_qualifications"), j.get("preferred_qualifications")) if x)
            url = "https://www.amazon.jobs" + (j.get("job_path") or "")
            yield {"id": j.get("id_icims") or j["id"], "title": j["title"], "location": j.get("normalized_location") or j.get("location"),
                   "country": j.get("country_code"), "remote": None, "url": url, "apply_url": j.get("url_next_step") or url,
                   "posted_at": utc(j.get("posted_date")), "description": text(desc), "work_type": j.get("job_schedule_type"),
                   "company": "Amazon Web Services (AWS)" if "web services" in entity.lower() else "Amazon"}
        if not jobs:
            break
        offset += len(jobs)


FETCH = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby, "smartrecruiters": fetch_smartrecruiters,
         "workable": fetch_workable, "breezy": fetch_breezy, "bamboohr": fetch_bamboohr, "teamtailor": fetch_teamtailor,
         "rippling": fetch_rippling, "workday": fetch_workday, "oracle": fetch_oracle, "pageup": fetch_pageup, "amazon": fetch_amazon}
JOB_COMPANY = {"amazon"}   # 一个站里有好几个公司名（法人）：入库用每个职位自己的公司名，不用名单上的
DETAIL = {"smartrecruiters": lambda j, b: detail_smartrecruiters(j), "bamboohr": lambda j, b: detail_bamboohr(j),
          "rippling": lambda j, b: detail_rippling(j),
          "workday": detail_workday, "oracle": detail_oracle}


def board_url(ats, board):
    """名单页上点开的地址（公司的招聘页）。"""
    if ats == "workday":
        host, tenant, site = board.split("/")
        return f"https://{host}/recruiting/{tenant}/{site}" if "myworkdaysite" in host else f"https://{host}/{site}"
    if ats == "oracle":
        host, site = board.split("/")
        return f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/requisitions"
    return {"greenhouse": f"https://job-boards.greenhouse.io/{board}", "lever": f"https://jobs.lever.co/{board}",
            "ashby": f"https://jobs.ashbyhq.com/{board}", "smartrecruiters": f"https://jobs.smartrecruiters.com/{board}",
            "workable": f"https://apply.workable.com/{board}", "breezy": f"https://{board}.breezy.hr",
            "bamboohr": f"https://{board}.bamboohr.com/careers", "teamtailor": f"https://{board}.teamtailor.com/jobs",
            "rippling": f"https://ats.rippling.com/{board}/jobs", "amazon": "https://www.amazon.jobs/en/search?country=AUS",
            "pageup": f"https://careers.pageuppeople.com/{board}/cw/en/listing/"}[ats]


# ── 筛选 ──
def config(conf):
    return {**DEFAULTS, **(conf or {}).get("ats", {})}


def want_title(title, cfg):
    return any_re(cfg["title_patterns"], title)


def want_location(j, cfg):
    """True = 要；False = 不要；None = 还不知道（地点要等拉了详情才有）。
    本地（墨尔本 / VIC）直接要；远程且在澳洲（或限 ANZ / APAC）要；在澳洲、又没写别的城市（只写 Australia 或郊区名）也要：
    宁可多看几个也不要漏。澳洲其他城市的非远程职位、海外职位不要。"""
    # 有的只把地区写在职位名的括号里（BambooHR「AI Engineer - Remote (ANZ)」），一起看
    loc = " ; ".join(s for s in [j.get("location") or ""] + re.findall(r"\(([^)]*)\)", j.get("title") or "") if s)
    country = (j.get("country") or "").strip().lower()
    if not loc and not country:
        return None
    if any_re(cfg["local_patterns"], loc):
        return True
    au = country in AU_CODES or any_re(cfg["au_patterns"], loc)
    remote = bool(j.get("remote")) or bool(re.search(r"\bremote\b|work from home|\bwfh\b", loc + " " + (j.get("title") or ""), re.I))
    if remote and (au or any_re(cfg["remote_region_patterns"], loc)):
        return True
    return au and not any_re(cfg["other_au_patterns"], loc)


# ── 名单 ──
def add_board(conn, ats, board, company, origin):
    """加一家；已经有了就不动（包括被关掉的）。返回是不是新加的。"""
    cur = conn.execute("INSERT OR IGNORE INTO ats_boards (ats, board, company, origin, enabled, added_at) VALUES (?,?,?,?,1,?)",
                       (ats, board, company, origin, now()))
    conn.commit()
    return cur.rowcount == 1


def discover_from_postings(conn):
    """SEEK / LinkedIn 帖子的官网投递链接 → 名单。公司名用帖子上的（和 SEEK / LinkedIn 写法一致，去重才对得上）。
    Greenhouse 短链接 / gh_jid 链接要发请求才认得出：认过的（认出来没认出来都算）记在 kv.ats_gh_tried，以后不再请求；
    拿不准的（网络、限流）不记，下次再试。"""
    have = {(r[0], r[1]) for r in conn.execute("SELECT ats, board FROM ats_boards")}
    rows = conn.execute("""SELECT json_extract(extra,'$.apply_url'), company FROM postings
                           WHERE source IN ('seek','linkedin') AND json_extract(extra,'$.apply_url') IS NOT NULL
                           ORDER BY first_seen""").fetchall()
    r = conn.execute("SELECT value FROM kv WHERE key='ats_gh_tried'").fetchone()
    tried = set(json.loads(r[0])) if r else set()
    found, n_tried = {}, len(tried)
    for url, company in rows:
        k = parse_url(url)
        if not k and needs_resolve(url):
            key = f"gh_jid:{gh_jid(url)}" if gh_jid(url) else url
            if key in tried:
                continue
            try:
                k = resolve_greenhouse(url)   # 网络请求：这期间不占写锁（上面已经读完）
            except Exception as e:
                print(f"[ats] Greenhouse 链接暂时认不出（{e}）：{url[:80]}", file=sys.stderr)
                continue
            tried.add(key)
        if k and k not in have and k not in found:
            found[k] = company
    if len(tried) != n_tried:
        conn.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('ats_gh_tried', ?)", (json.dumps(sorted(tried)),))
        conn.commit()
    return sum(add_board(conn, ats, board, company, "apply_url") for (ats, board), company in found.items())


def slugs(company):
    """公司名 → 可能的代号：「Heidi Health Pty Ltd」→ heidihealth、heidi-health。"""
    words = re.sub(r"[^a-z0-9 ]+", " ", rules.norm_company(company)).split()
    if not words:
        return []
    return list(dict.fromkeys(["".join(words), "-".join(words)]))


def _name_ok(found, company):
    """接口给了公司名的，要和我们的公司名规范化后完全相等，防止同名代号是别家公司（「Shield」≠「Shield AI」）。
    对不上就当没找到：漏一家比混进别家公司好，漏的可以在网页上贴链接手动加。"""
    if not found:
        return True
    a, b = rules.norm_company(found), rules.norm_company(company)
    return bool(a) and a == b


def try_board(ats, board, company=None, check_name=True):
    """这个代号在这个招聘系统上有没有招聘页：有职位才算。
    返回 (职位数, 接口给的公司名)；确定没有（404、没有职位、公司名对不上）返回 None；
    拿不准（断网、超时、限流、5xx）返回 "unknown"，这家公司下次再试，不能记成"没有"。"""
    _local.no_retry = True   # 试代号、网页上手动加都不等限流（网页请求 20 秒超时），被限流就是"拿不准"
    try:
        jobs = list(FETCH[ats](board)) if ats not in ("workday", "oracle") else list(_take(FETCH[ats](board), 40))
    except urllib.error.HTTPError as e:
        return None if e.code in (400, 403, 404, 410) else "unknown"
    except (ValueError, KeyError, TypeError, ET.ParseError):   # 返回的不是职位数据
        return None
    except Exception:
        return "unknown"
    finally:
        _local.no_retry = False
    if not jobs:
        return None
    found = next((j.get("company") for j in jobs if j.get("company")), None)
    if ats == "breezy" and found and rules.norm_company(found) == rules.norm_company(board):
        found = None   # Breezy 的 company.name 常常就是账号代号（friendly_id），等于没给
    if check_name and company:
        if not _name_ok(found, company):
            return None
        if not found and not any(_in_au(j) for j in jobs):
            return None   # 没法核对公司名：至少要有一个澳洲职位才算（试的公司都来自澳洲的帖子）
    return len(jobs), found


AU_PLACES = [r"australia", r"melbourne", r"\bvic\b", r"victoria", r"sydney", r"\bnsw\b", r"brisbane", r"queensland", r"perth",
             r"adelaide", r"canberra", r"hobart", r"darwin", r"gold coast"]   # 不用 WA / SA / ACT：美国地址里也有


def _in_au(j):
    return (j.get("country") or "").strip().lower() in AU_CODES or any_re(AU_PLACES, j.get("location") or "")


def _take(it, n):
    for i, x in enumerate(it):
        if i >= n:
            return
        yield x


def probe(company):
    """按公司名去各招聘系统试代号。返回 (试中的 [(ats, board)], 有没有拿不准的)。只发请求，不写库。"""
    cands = [(ats, s) for s in slugs(company) for ats in PROBE_ATS]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda c: (c, try_board(c[0], c[1], company)), cands))
    hits, seen_ats = [], set()
    for (ats, s), r in res:
        if isinstance(r, tuple) and ats not in seen_ats:
            hits.append((ats, s)); seen_ats.add(ats)
    return hits, any(r == "unknown" for _, r in res)


def probe_companies(conn, limit=PROBE_PER_RUN):
    """还没试过的公司（没被过滤、不是中介的职位上的，职位多的先试），每家试一次，结果记进 ats_probes。返回 (试了几家, 新加几家)。
    有拿不准的请求（断网等）且一个都没试中的公司不记，下次再试；连续 3 家这样就停（多半是断网了）。"""
    rows = conn.execute("""SELECT j.company, j.company_norm, count(*) n FROM jobs j JOIN postings p ON p.id = j.primary_posting_id
                           WHERE j.filtered = 0 AND p.is_agency = 0 AND j.company_norm <> ''
                             AND j.company_norm NOT IN (SELECT company_norm FROM ats_probes)
                           GROUP BY j.company_norm ORDER BY n DESC LIMIT ?""", (limit,)).fetchall()
    tried = added = unsure_streak = 0
    for r in rows:
        hits, unsure = probe(r["company"])   # 网络请求：这期间不占写锁
        if unsure and not hits:
            unsure_streak += 1
            if unsure_streak >= 3:
                break
            continue
        unsure_streak = 0
        tried += 1
        for ats, board in hits:
            added += add_board(conn, ats, board, r["company"], "probe")
        conn.execute("INSERT OR REPLACE INTO ats_probes (company_norm, company, tried_at, found) VALUES (?,?,?,?)",
                     (r["company_norm"], r["company"], now(), ", ".join(f"{a}:{b}" for a, b in hits) or None))
        conn.commit()
    return tried, added


def add(conn, q, origin="manual"):
    """网页 / 命令行手动加一家：q 是招聘页链接或公司名。返回 {"added": [...], "message": ...}。"""
    q = (q or "").strip()
    if not q:
        return {"added": [], "message": "空的"}
    if re.match(r"https?://", q, re.I):
        k = parse_url(q)
        if not k:
            return {"added": [], "message": "认不出这个链接的招聘系统（支持：" + "、".join(LABEL.values()) + "）"}
        r = try_board(*k, check_name=False)
        if r == "unknown":
            return {"added": [], "message": f"{LABEL[k[0]]} 的接口现在连不上，过一会再试"}
        if not r:
            return {"added": [], "message": f"{LABEL[k[0]]} 上「{k[1]}」现在没有职位，或者接口打不开"}
        company = r[1] or k[1]
        new = add_board(conn, k[0], k[1], company, origin)
        return {"added": [{"ats": k[0], "board": k[1], "company": company}] if new else [],
                "message": f"已加：{company}（{LABEL[k[0]]}，{r[0]} 个职位）" if new else "名单里已经有了"}
    hits, unsure = probe(q)
    if not hits and unsure:
        return {"added": [], "message": "有的招聘系统现在连不上，过一会再试"}
    if not hits:
        return {"added": [], "message": f"没找到「{q}」：试了 {'、'.join(LABEL[a] for a in PROBE_ATS)}（代号 {'、'.join(slugs(q)) or '无'}）。可以直接贴它的招聘页链接"}
    added = [{"ats": a, "board": b, "company": q} for a, b in hits if add_board(conn, a, b, q, origin)]
    names = "、".join(f"{LABEL[a]}（{b}）" for a, b in hits)
    return {"added": added, "message": f"已加：{q} — {names}" if added else f"名单里已经有了：{names}"}


# ── 抓取 ──
def too_old(j, cfg):
    """发布超过 max_age_days 天：只要有一个日期在期限内就不算老（Workday 列表的天数、发布时间）。没有日期的不算老（判断不了）。"""
    days = cfg.get("max_age_days") or 0
    if not days:
        return False
    ages = []
    if j.get("_age_days") is not None:
        ages.append(j["_age_days"])
    if j.get("posted_at"):
        try:
            ages.append((datetime.now(timezone.utc) - datetime.fromisoformat(j["posted_at"].replace("Z", "+00:00"))).days)
        except ValueError:
            pass
    return bool(ages) and min(ages) > days


def crawl_board(b, cfg, known, search, throttled=None, old=None, old_now=None):
    """拉一家：yield 交给 Ingestor.add 的帖子。已见的只带必填字段（更新 last_seen）。
    太老的新职位（too_old）不入库，id 记进 old_now；old 是以前记下的，这一轮直接跳过、不再拉详情
    （BambooHR、Rippling 的日期要拉详情才有，不记的话每轮都要白拉一遍）。
    throttled：这一轮拉详情被限流过的招聘系统（多家共用，crawl 传进来）。限流是按 IP、跨公司的（Workday），
    一家被限了，同一系统后面的公司这一轮都不再拉详情，免得每家先白等 25 秒。"""
    ats, board = b["ats"], b["board"]
    throttled = set() if throttled is None else throttled
    old = set() if old is None else old
    old_now = set() if old_now is None else old_now
    skipped = 0
    for j in FETCH[ats](board):
        if not j.get("title") or not want_title(j["title"], cfg):
            continue
        if want_location(j, cfg) is False:
            continue
        sid = f"{ats}:{board}:{j['id']}"
        if sid in known:
            yield {"source": "ats", "source_id": sid, "search": search}
            continue
        if sid in old or too_old(j, cfg):   # 列表上就看得出老的：不拉详情
            old_now.add(sid)
            continue
        if ats in DETAIL:
            if ats in throttled:   # 等过还被限流：剩下的新职位这一轮不拉详情、不入库，下一轮再拉
                skipped += 1
                continue
            try:
                DETAIL[ats](j, board)
            except Exception as e:   # 单条拉不到 JD 不影响整家
                print(f"[ats] {LABEL[ats]} {board} {j['id']} 详情获取失败: {e}", file=sys.stderr)
                if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                    throttled.add(ats)
                if ats == "workday" or ats in throttled:   # Workday 不拉详情连地点和链接都没有
                    continue
            time.sleep(1 if ats == "workday" else 0.3)
        if not want_location(j, cfg):   # 拉了详情地点才完整（Workday 多地点、Oracle 等）；还是不知道的不要
            continue
        if too_old(j, cfg):   # 拉了详情才有日期的（BambooHR、Rippling、Workday 的 startDate）
            old_now.add(sid)
            continue
        remote = bool(j.get("remote")) or bool(re.search(r"\bremote\b", j.get("location") or "", re.I))
        url = j.get("url") or j.get("apply_url")
        yield {"source": "ats", "source_id": sid, "search": search, "url": url, "title": j["title"],
               "company": (j.get("company") if ats in JOB_COMPANY else None) or b["company"] or j.get("company"), "location": (j.get("location") or ("Remote" if remote else ""))[:300] or None,
               "posted_at": j.get("posted_at"), "description": j.get("description"), "work_type": j.get("work_type"),
               "work_arrangement": "Remote" if remote else None, "salary": j.get("salary"),
               "extra": {"ats": ats, "board": board, "quick_apply": False, "apply_url": j.get("apply_url") or url}}
    if skipped:
        print(f"[ats] {LABEL[ats]} {board} 被限流，还有 {skipped} 个新职位下一轮再拉", file=sys.stderr)


def crawl(conn, ing, cfg, is_network_error=lambda e: False, since=None):
    """拉名单上所有启用的公司（给了 since 就只拉 since 之后还没拉过的：断网恢复后接着拉）。
    每家的结果 / 错误记在 ats_boards。返回 (看到几条, 新增几条, 出错的家数, 拉了几家, 网络错误)。
    遇到网络错误就停下，交给调用方等网络。招聘页 404：这家多半换了招聘系统，自动关掉。"""
    known = ing.known_ids("ats")
    boards = conn.execute("SELECT * FROM ats_boards WHERE enabled=1 AND (? IS NULL OR checked_at IS NULL OR checked_at < ?) ORDER BY id",
                          (since, since)).fetchall()
    seen = new = failed = done = 0
    net_err = None
    throttled = set()
    # 太老、没入库的职位 id（kv.ats_old）。只有 crawl 写这个键；读和写之间有网络请求，不占写锁
    r = conn.execute("SELECT value FROM kv WHERE key='ats_old'").fetchone()
    old, old_now, crawled = set(json.loads(r[0])) if r else set(), set(), set()
    for b in boards:
        n_seen = n_new = 0
        err, disable = None, False
        try:
            for p in crawl_board(b, cfg, known, f"官网 · {LABEL[b['ats']]}", throttled, old, old_now):
                r = ing.add(p)
                conn.commit()
                n_seen += 1
                if r == "new":
                    n_new += 1
                    known.add(p["source_id"])
        except urllib.error.HTTPError as e:
            err, disable = f"HTTP {e.code}", e.code == 404
        except Exception as e:
            if is_network_error(e):   # 不记成这家出错、不更新 checked_at：网络恢复后从这家接着拉
                net_err = e
                seen += n_seen; new += n_new
                break
            err = f"{type(e).__name__}: {e}"[:300]
        if err:
            failed += 1
            print(f"[ats] {b['company']}（{LABEL[b['ats']]} {b['board']}）出错：{err}", file=sys.stderr)
        # enabled 只会被关掉、不会被打开：拉的过程中用户可能在网页上关了这家
        conn.execute("UPDATE ats_boards SET checked_at=?, jobs=?, error=?, enabled=enabled AND ? WHERE id=?",
                     (now(), n_seen if not err else b["jobs"], ("404：招聘页不存在了，已自动关掉" if disable else err), 0 if disable else 1, b["id"]))
        conn.commit()
        seen += n_seen; new += n_new
        done += 1
        if not err:
            crawled.add(f"{b['ats']}:{b['board']}:")
        time.sleep(0.5)
    # 这一轮拉完的公司只留这一轮还看到的（下架的自然去掉）；没拉到的公司原样保留
    keep = {s for s in old if not any(s.startswith(k) for k in crawled)} | old_now
    conn.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('ats_old', ?)", (json.dumps(sorted(keep)),))
    conn.commit()
    return seen, new, failed, done, net_err


def boards(conn):
    rows = [dict(r) for r in conn.execute("SELECT * FROM ats_boards ORDER BY enabled DESC, company COLLATE NOCASE")]
    for r in rows:
        r["label"], r["url"] = LABEL.get(r["ats"], r["ats"]), board_url(r["ats"], r["board"])
    total = conn.execute("""SELECT count(DISTINCT j.company_norm) FROM jobs j JOIN postings p ON p.id = j.primary_posting_id
                            WHERE j.filtered = 0 AND p.is_agency = 0 AND j.company_norm <> ''""").fetchone()[0]
    done = conn.execute("SELECT count(*) FROM ats_probes").fetchone()[0]
    return {"boards": rows, "probe": {"done": done, "total": max(total, done)}}


if __name__ == "__main__":
    from db import connect
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        for r in boards(connect())["boards"]:
            print(f"{'  ' if r['enabled'] else '关'} {r['company']:<32} {r['label']:<16} {r['origin']:<9} {r['jobs'] if r['jobs'] is not None else '-':>4}  {r['error'] or ''}")
    elif cmd == "add":
        print(add(connect(), sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "manual")["message"])
    elif cmd == "fetch":
        import tomllib
        cfg = config(tomllib.load(open(rules.config_path("searches.toml"), "rb")))
        for p in crawl_board({"ats": sys.argv[2], "board": sys.argv[3], "company": None}, cfg, set(), "test"):
            print(json.dumps(p, ensure_ascii=False))
