"""找内推：大厂名单 + 内推联系人记录。

大厂（澳洲叫得上名字的公司）冷投基本没回音，只有找人内推才有反应（用户多年的经验，2026-12-11）。
所以名单上公司的职位在网页上标「先找内推」，详情里先给找人的链接和联系记录，投递按钮放后面。

- 名单 = 代码里的 BIG_SEED + 网页上的增删（kv.big_companies：{"add": {key: 展示名}, "remove": [key]}）。
  按 company_key 完整相等匹配，不用子串（「Bendigo Kangan Institute」不能因为有 Bendigo 就算大厂）。
- 内推联系人（表 referrals）按公司记（company_key），同一家公司的几个职位共用；
  已联系超过 FOLLOWUP_DAYS 天还没回音的，网页上提示该跟进了。
"""
import json
from datetime import datetime, timezone

from db import now
from rules import norm_company

FOLLOWUP_DAYS = 5
REF_STATUSES = ["contacted", "replied", "referred", "declined"]   # 已联系 / 回复了 / 已帮我推 / 不帮忙

# 每组第一个是展示名，后面是别的写法（SEEK / LinkedIn / 官网上见过的）。按 company_key 比较，
# 「Pty Ltd」「Australia」「Group」这类后缀不用列。
BIG_SEED = [
    # 科技
    ["Amazon", "Amazon Web Services (AWS)", "Amazon Web Services", "AWS"], ["Google", "Alphabet"], ["Microsoft"], ["Apple"],
    ["Meta", "Facebook"], ["Atlassian"], ["Canva"], ["Salesforce"], ["IBM"], ["Oracle"], ["Cisco", "Cisco Systems"], ["Adobe"],
    ["NVIDIA"], ["Intel"], ["SAP"], ["ServiceNow"], ["Dell Technologies", "Dell"], ["HP", "Hewlett Packard Enterprise", "HPE"],
    ["Xero"], ["MYOB"], ["SEEK"], ["REA Group", "REA"], ["carsales", "carsales.com"], ["Afterpay", "Block"], ["Zip Co", "Zip"],
    ["Airwallex"], ["Culture Amp"], ["SafetyCulture"], ["Employment Hero"], ["Linktree"], ["Tyro", "Tyro Payments"],
    ["Domain"], ["Computershare"], ["Aristocrat", "Aristocrat Leisure"],
    # 四大、咨询、外包
    ["Deloitte"], ["PwC", "PricewaterhouseCoopers"], ["EY", "Ernst & Young"], ["KPMG"], ["Accenture"], ["Capgemini"],
    ["Infosys"], ["TCS", "Tata Consultancy Services"], ["Wipro"], ["Cognizant"], ["DXC Technology", "DXC"], ["Thoughtworks"],
    ["McKinsey & Company", "McKinsey"], ["Boston Consulting Group", "BCG"], ["Bain & Company", "Bain"],
    # 银行、保险、养老金
    ["Commonwealth Bank", "Commonwealth Bank of Australia", "CommBank", "CBA"], ["NAB", "National Australia Bank"],
    ["ANZ", "Australia and New Zealand Banking Group", "ANZ Bank"], ["Westpac"], ["Macquarie", "Macquarie Group", "Macquarie Bank"],
    ["Bendigo Bank", "Bendigo and Adelaide Bank"], ["Suncorp"], ["IAG", "Insurance Australia Group"], ["Medibank"], ["Bupa"],
    ["Allianz"], ["QBE", "QBE Insurance"], ["AMP"], ["AustralianSuper"], ["Aware Super"], ["UniSuper"], ["HESTA"],
    # 零售
    ["Kmart"], ["Target"], ["Officeworks"], ["Bunnings", "Bunnings Warehouse"], ["Wesfarmers", "Wesfarmers Health"],
    ["Coles", "Coles Supermarkets"], ["Woolworths", "Woolworths Supermarkets"], ["JB Hi-Fi", "JB HiFi"],
    ["Chemist Warehouse"], ["Myer"], ["David Jones"], ["Harvey Norman"], ["Aldi", "ALDI Australia"], ["IKEA"],
    # 电信、能源、交通、其他
    ["Telstra"], ["Optus"], ["TPG Telecom", "TPG"], ["Vodafone"], ["NBN Co", "nbn"], ["Australia Post"], ["Qantas"],
    ["Virgin Australia"], ["BHP"], ["Rio Tinto"], ["Woodside", "Woodside Energy"], ["Origin Energy", "Origin"], ["AGL", "AGL Energy"],
    ["EnergyAustralia"], ["Transurban"], ["Lendlease"], ["Downer"], ["Ramsay Health Care"], ["CSL"], ["Cochlear"],
    ["Tabcorp"], ["Crown Resorts", "Crown"], ["Nine", "Nine Entertainment"], ["News Corp", "News Corp Australia"],
]

_TAIL = {"group", "holdings", "anz", "of", "and", "new", "zealand", "nz"}


def company_key(name):
    """比较用的公司名：norm_company（已经去掉 Pty / Ltd / Australia 等）再去掉结尾的 Group / Holdings / ANZ / 「of」。
    「Kmart Australia Limited」「Kmart」→ kmart；「Commonwealth Bank of Australia」→ commonwealth bank。"""
    words = norm_company(name).split()
    while len(words) > 1 and words[-1] in _TAIL:
        words.pop()
    return " ".join(words)


def _overrides(conn):
    r = conn.execute("SELECT value FROM kv WHERE key='big_companies'").fetchone()
    d = json.loads(r[0]) if r else {}
    return {"add": d.get("add") or {}, "remove": d.get("remove") or []}


def _seed_keys():
    return {company_key(n) for group in BIG_SEED for n in group}


def big_table(conn):
    """{company_key: 展示名}：初始名单 + 网页上加的 − 网页上去掉的。"""
    out = {}
    for group in BIG_SEED:
        for name in group:
            out[company_key(name)] = group[0]
    o = _overrides(conn)
    out.update(o["add"])
    for k in o["remove"]:
        out.pop(k, None)
    out.pop("", None)
    return out


def is_big(table, company):
    return company_key(company) in table


def set_big(conn, company, on):
    """网页上「标为大厂 / 不算大厂」。读-改-写，用 BEGIN IMMEDIATE。返回改完的 big_table。"""
    k = company_key(company)
    if not k:
        raise ValueError("company required")
    conn.execute("BEGIN IMMEDIATE")
    try:
        o = _overrides(conn)
        if on:
            o["remove"] = [x for x in o["remove"] if x != k]
            if k not in _seed_keys():   # 初始名单里的只是撤销「不算大厂」，不算自己加的
                o["add"][k] = company.strip()
        else:
            o["add"].pop(k, None)
            if k in _seed_keys() and k not in o["remove"]:   # 自己加的去掉就行；初始名单里的才记「不算大厂」
                o["remove"].append(k)
        conn.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('big_companies', ?)", (json.dumps(o, ensure_ascii=False),))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return big_table(conn)


def overrides_list(conn):
    """「我的」页显示：自己加的、自己去掉的（可以撤销）。"""
    o = _overrides(conn)
    seed = {}
    for group in BIG_SEED:
        for name in group:
            seed.setdefault(company_key(name), group[0])
    return {"added": sorted(o["add"].values(), key=str.lower),
            "removed": sorted((seed.get(k, k) for k in o["remove"]), key=str.lower), "seed": len(BIG_SEED)}


# ── 内推联系人 ──
def _days(ts):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(ts.replace("Z", "+00:00"))).days
    except (AttributeError, ValueError):
        return None


def _row(r):
    d = dict(r)
    days = _days(d["contacted_at"])
    d["due"] = d["status"] == "contacted" and days is not None and days >= FOLLOWUP_DAYS   # 该跟进了
    d["days"] = days
    return d


def list_for(conn, company):
    return [_row(r) for r in conn.execute("SELECT * FROM referrals WHERE company_key=? ORDER BY contacted_at DESC, id DESC",
                                          (company_key(company),))]


def summary(conn):
    """{company_key: {"n": 联系了几个人, "due": 该跟进的人数, "referred": 帮我推了的人数}}，列表卡片用。"""
    out = {}
    for r in conn.execute("SELECT company_key, status, contacted_at FROM referrals"):
        s = out.setdefault(r["company_key"], {"n": 0, "due": 0, "referred": 0})
        s["n"] += 1
        s["referred"] += r["status"] == "referred"
        s["due"] += _row({"status": r["status"], "contacted_at": r["contacted_at"]})["due"]
    return out


def save(conn, b):
    """加一个联系人（没有 id）或改一个（有 id）。字段：company、name、url、status、note、contacted_at（YYYY-MM-DD，可省）。"""
    status = b.get("status") or "contacted"
    if status not in REF_STATUSES:
        raise ValueError(f"status must be one of {REF_STATUSES}")
    name = str(b.get("name") or "").strip()[:200]
    if not name:
        raise ValueError("name required")
    url, note = str(b.get("url") or "").strip()[:500] or None, str(b.get("note") or "").strip()[:2000] or None
    contacted = str(b.get("contacted_at") or "").strip()
    contacted = f"{contacted[:10]}T00:00:00Z" if len(contacted) >= 10 and contacted[4] == "-" else None
    if b.get("id"):
        n = conn.execute("UPDATE referrals SET name=?, url=?, status=?, note=?, contacted_at=coalesce(?, contacted_at), updated_at=? WHERE id=?",
                         (name, url, status, note, contacted, now(), int(b["id"]))).rowcount
        conn.commit()
        if not n:
            return None
        rid = int(b["id"])
    else:
        company = str(b.get("company") or "").strip()[:200]
        if not company_key(company):
            raise ValueError("company required")
        rid = conn.execute("""INSERT INTO referrals (company_key, company, name, url, status, note, contacted_at, updated_at)
                              VALUES (?,?,?,?,?,?,?,?)""", (company_key(company), company, name, url, status, note, contacted or now(), now())).lastrowid
        conn.commit()
    return _row(conn.execute("SELECT * FROM referrals WHERE id=?", (rid,)).fetchone())


def delete(conn, rid):
    n = conn.execute("DELETE FROM referrals WHERE id=?", (rid,)).rowcount
    conn.commit()
    return bool(n)
