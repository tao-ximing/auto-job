"""跑一遍所有搜索并写进 jobs.db。

用法:
  python3 run.py                    # SEEK + LinkedIn，SEEK 看最近 3 天，LinkedIn 看最近 24 小时
  python3 run.py --only seek
  python3 run.py --only ats         # 公司官网职位（ats.py），不看间隔
  python3 run.py --seek-days 7 --linkedin-window week --linkedin-max-new 40

每个平台一条 runs 记录。抓到 0 条也算异常（多半是登录过期或页面改版），网页顶部会显示警告。
"""
import argparse, json, os, socket, subprocess, sys, tempfile, time, tomllib, traceback, urllib.error
import ats, linkedin_guest, rules, seek
from db import ACTIVE_SQL, PENDING_SQL, STATUS_LABEL, connect, now
from ingest import Ingestor

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOWS = {"24h": 86400, "week": 604800, "month": 2592000}


# ── 网络：短暂断网（实测 2026-12-05 断了几分钟，整轮三个来源全报错、每分钟的邮件检查崩溃推送）时等一等再继续 ──
NET_WAIT = 600    # 一轮里最多等这么久（秒）；等过一次还不通，这一轮后面的来源只再试一下、不再等
NET_STEP = 15
HOSTS = {"seek": "au.seek.com", "linkedin": "www.linkedin.com", "gmail": "gmail.googleapis.com", "ats": "boards-api.greenhouse.io"}
_net_gave_up = False


def is_network_error(e):
    """连不上 / DNS 失败 / 超时算网络问题；服务器回了 4xx / 5xx（HTTPError）不算。看整条异常链。"""
    while e is not None:
        if isinstance(e, urllib.error.HTTPError):
            return False
        if isinstance(e, (socket.gaierror, TimeoutError, ConnectionError)) or (
                isinstance(e, urllib.error.URLError) and isinstance(e.reason, OSError)):
            return True
        e = e.__cause__ or e.__context__
    return False


def net_ok(host):
    try:
        socket.create_connection((host, 443), timeout=10).close()
        return True
    except OSError:
        return False


def wait_for_network(host):
    """能连上 host:443 就返回 True；连不上每 NET_STEP 秒试一次，最多 NET_WAIT 秒（整轮只等一次）。"""
    global _net_gave_up
    deadline = time.monotonic() + (0 if _net_gave_up else NET_WAIT)
    while True:
        if net_ok(host):
            return True
        if time.monotonic() >= deadline:
            _net_gave_up = True
            return False
        print(f"[net] 连不上 {host}，{NET_STEP} 秒后再试", file=sys.stderr)
        time.sleep(NET_STEP)


def net_down_error(source):
    return f"网络不通：等了 {NET_WAIT // 60} 分钟还连不上 {HOSTS[source]}，这一轮跳过"


def start_run(conn, source):
    rid = conn.execute("INSERT INTO runs (source, started_at) VALUES (?,?)", (source, now())).lastrowid
    conn.commit()
    return rid


def finish_run(conn, rid, seen, new, error=None, zero_ok=False):
    if not error and seen == 0 and not zero_ok:
        error = "所有搜索都返回 0 条，可能是登录过期或页面改版"
    conn.execute("UPDATE runs SET finished_at=?, seen=?, new=?, error=? WHERE id=?", (now(), seen, new, error, rid))
    conn.commit()


def run_seek(conn, ing, conf, days):
    rid, new, err = start_run(conn, "seek"), 0, None
    known, seen_ids = ing.known_ids("seek"), set()   # seen 按帖子去重：重试同一条搜索时不重复计数
    if not wait_for_network(HOSTS["seek"]):
        finish_run(conn, rid, 0, 0, net_down_error("seek"))
        return 0, 0
    try:
        for s in conf["seek"]:
            n0 = new
            for attempt in (1, 2):   # 网络问题（断网、超时）等网络恢复后把这条搜索重来一次；已入库的不会重复拉 JD
                try:
                    for p in seek.search(s["name"], s["params"], days=days, known=known):
                        r = ing.add(p)
                        conn.commit()   # 每条都提交：拉 JD 很慢，攒着不提交会一直占着写锁，网页上点按钮会报 database is locked
                        seen_ids.add(str(p["source_id"]))
                        if r == "new":
                            new += 1
                            known.add(str(p["source_id"]))
                    break
                except Exception as e:
                    if attempt == 2 or not is_network_error(e):
                        raise
                    print(f"[seek] {s['name']}: 网络出错（{e}），等网络恢复后重试", file=sys.stderr)
                    if not wait_for_network(HOSTS["seek"]):
                        raise
            print(f"[seek] {s['name']}: 新 {new - n0}", file=sys.stderr)
    except Exception:
        err = traceback.format_exc(limit=3)
        print(err, file=sys.stderr)
    seen = len(seen_ids)
    finish_run(conn, rid, seen, new, err)
    return seen, new


SEEK_LINKS_PER_RUN = 20


def resolve_seek_links(conn):
    """SEEK 外部投递职位的官网链接（seek_links.mjs，要登录）。只查规则放行、待处理、还没查过的；每个只查一次。
    出错只打日志，不算抓取出错（按钮退回打开 SEEK 职位页）。"""
    rows = conn.execute("""SELECT p.id, p.source_id, p.extra FROM postings p JOIN jobs j ON j.id=p.job_id
        WHERE p.source='seek' AND j.filtered=0 AND j.status IN ('new','shortlisted')
          AND json_extract(p.extra, '$.quick_apply') = 0
          AND json_extract(p.extra, '$.apply_url') IS NULL AND json_extract(p.extra, '$.apply_url_tried') IS NULL
        ORDER BY p.id DESC LIMIT ?""", (SEEK_LINKS_PER_RUN,)).fetchall()
    if not rows:
        return 0
    try:
        p = subprocess.run(["node", os.path.join(HERE, "seek_links.mjs"), *[r["source_id"] for r in rows]],
                           capture_output=True, text=True, cwd=HERE, timeout=60 + 40 * len(rows))
        if p.returncode != 0:
            print(f"[seek-links] 退出码 {p.returncode}：{p.stderr.strip()[-300:]}", file=sys.stderr)
            return 0
        found = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception as e:
        print(f"[seek-links] {e}", file=sys.stderr)
        return 0
    n = 0
    for r in rows:
        if r["source_id"] not in found:
            continue
        ex = json.loads(r["extra"] or "{}") | {"apply_url_tried": now()}
        if found[r["source_id"]]:
            ex["apply_url"] = found[r["source_id"]]; n += 1
        conn.execute("UPDATE postings SET extra=? WHERE id=?", (json.dumps(ex, ensure_ascii=False), r["id"]))
    conn.commit()
    return n


def run_linkedin(conn, ing, conf, window, max_pages, max_new):
    rid, seen, new, err = start_run(conn, "linkedin"), 0, 0, None
    cfg = {"searches": conf["linkedin"], "known": sorted(ing.known_ids("linkedin")),
           "tpr": WINDOWS[window], "maxPages": max_pages, "maxNew": max_new}
    if not wait_for_network(HOSTS["linkedin"]):
        finish_run(conn, rid, 0, 0, net_down_error("linkedin"))
        return 0, 0
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(cfg, f)
    try:
        for attempt in (1, 2):
            proc = subprocess.Popen(["node", os.path.join(HERE, "linkedin.mjs"), f.name], stdout=subprocess.PIPE, text=True, cwd=HERE)
            for line in proc.stdout:
                if not line.strip():
                    continue
                r = ing.add(json.loads(line))
                conn.commit()   # 每条都提交（同上，登录模式约 25 秒才出一条）
                seen += 1
                new += r == "new"
            conn.commit()
            code = proc.wait()
            # 退出码 3 = 打不开登录页 / 一张卡片都没读到。断网时也是 3，不能当成登录失效：等网络恢复后重跑一次
            if code != 3 or attempt == 2 or net_ok(HOSTS["linkedin"]):
                break
            print("[linkedin] 登录模式失败时网络不通，等网络恢复后重跑", file=sys.stderr)
            if not wait_for_network(HOSTS["linkedin"]):
                break
        if code == 3 and not net_ok(HOSTS["linkedin"]):
            err = net_down_error("linkedin")
        elif code == 3:
            # 登录失效：改用不登录模式把这一轮抓完，同时在网页上标红提醒重新登录
            print("[linkedin] 登录模式不可用，改用不登录模式", file=sys.stderr)
            s2, n2, gerr = run_linkedin_guest(conn, ing, conf, cfg)
            seen, new = seen + s2, new + n2
            err = ("登录模式不可用（登录失效，或还没登录桌面），本次用不登录模式抓取" + (f"（{gerr}）" if gerr else "")
                   + "。登录失效的话运行 node browser.mjs login")
        elif code != 0:
            err = f"linkedin.mjs 退出码 {code}"
    except Exception:
        err = traceback.format_exc(limit=3)
    finally:
        os.unlink(f.name)
    if err:
        print(err, file=sys.stderr)
    finish_run(conn, rid, seen, new, err)
    return seen, new


def run_linkedin_guest(conn, ing, conf, cfg):
    seen = new = 0
    known = set(cfg["known"])
    try:
        for s in conf["linkedin"]:
            for p in linkedin_guest.search(s, known=known, tpr=cfg["tpr"], max_new=cfg["maxNew"]):
                r = ing.add(p)
                conn.commit()
                seen += 1
                if r == "new":
                    new += 1
                    known.add(p["source_id"])
            print(f"[linkedin-guest] {s['name']}: 累计新增 {new}", file=sys.stderr)
    except linkedin_guest.RateLimited as e:
        conn.commit()
        return seen, new, f"被限流 {e}，提前停止"
    except Exception as e:
        conn.commit()
        return seen, new, f"出错: {e}"
    return seen, new, None


# ── 公司官网职位（ats.py）──
ATS_MIN_INTERVAL = 170   # 分钟：官网职位约 3 小时抓一次（定时器每小时触发，有随机延迟，差几分钟也算到点）

def ats_due(conn, min_interval):
    if not min_interval:
        return True
    r = conn.execute("SELECT (julianday('now') - julianday(max(started_at))) * 1440 FROM runs WHERE source='ats'").fetchone()
    return r[0] is None or r[0] >= min_interval


def run_ats(conn, ing, conf):
    """先补名单（官网链接里认出来的、按公司名试代号的），再把名单上的公司全拉一遍。
    单家出错只记在 ats_boards.error；全部出错或网络一直不通才记 runs.error。抓到 0 条不算错（可能真的没有合适的）。"""
    rid, seen, new, err = start_run(conn, "ats"), 0, 0, None
    if not wait_for_network(HOSTS["ats"]):
        finish_run(conn, rid, 0, 0, net_down_error("ats"), zero_ok=True)
        return 0, 0
    try:
        found = ats.discover_from_postings(conn)
        tried, probed = ats.probe_companies(conn)
        print(f"[ats] 名单：从官网链接新加 {found} 家；按公司名试了 {tried} 家，新加 {probed} 家", file=sys.stderr)
        t0, failed, total = now(), 0, 0
        for attempt in (1, 2):   # 中途断网：等网络恢复后接着拉还没拉的
            s, n, f, b, net = ats.crawl(conn, ing, ats.config(conf), is_network_error, since=t0)
            seen, new, failed, total = seen + s, new + n, failed + f, total + b
            if not net:
                break
            print(f"[ats] 网络出错（{net}），等网络恢复后接着拉", file=sys.stderr)
            if attempt == 2 or not wait_for_network(HOSTS["ats"]):
                err = net_down_error("ats")
                break
        if not err and total and failed >= total:
            err = f"{total} 家公司全部出错（看网页「官网公司名单」）"
        print(f"[ats] 拉了 {total} 家，出错 {failed} 家", file=sys.stderr)
    except Exception:
        err = traceback.format_exc(limit=3)
        print(err, file=sys.stderr)
    finish_run(conn, rid, seen, new, err, zero_ok=True)
    return seen, new


GMAIL_LOCK = os.path.join(HERE, ".gmail.lock")


def gmail_lock(wait=True):
    """每分钟的邮件检查和每小时的整轮都会同步 Gmail，用文件锁避免同时处理同一封邮件。拿不到锁（wait=False）返回 None。"""
    import fcntl
    f = open(GMAIL_LOCK, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        f.close()
        return None
    return f   # 进程退出或 close 时释放


def run_gmail(conn):
    """同步 Gmail（没授权就跳过）。返回 sync 的统计或 None。"""
    if not os.path.exists(os.path.join(HERE, "token.json")):
        return None
    import gmail_sync
    lock = gmail_lock()
    rid, stats, err = start_run(conn, "gmail"), None, None
    if not wait_for_network(HOSTS["gmail"]):
        finish_run(conn, rid, 0, 0, net_down_error("gmail"), zero_ok=True)
        lock.close()
        return None
    try:
        try:
            stats = gmail_sync.sync(conn)
        except Exception as e:   # 网络问题：等恢复后重来一次（临时错误不推进 historyId，重来不会漏、不会重复处理）
            if not is_network_error(e) or not wait_for_network(HOSTS["gmail"]):
                raise
            print(f"[gmail] 网络出错（{e}），网络恢复后重试", file=sys.stderr)
            stats = gmail_sync.sync(conn)
        # 匹配不上的邮件：去 SEEK / LinkedIn 搜这个职位，找到就入库并关联
        import email_lookup
        lk = email_lookup.run(conn, Ingestor(conn))
        stats.update(lookup_tried=lk["tried"], lookup_matched=lk["matched"])
        stats["unmatched"] = max(stats.get("unmatched", 0) - lk["matched"], 0)
    except Exception:
        err = traceback.format_exc(limit=3)
        print(err, file=sys.stderr)
    finish_run(conn, rid, (stats or {}).get("seen", 0), (stats or {}).get("stored", 0), err, zero_ok=True)
    lock.close()
    return stats


def gmail_poll():
    """每分钟跑一次（auto-job-mail.timer）：先用 historyId 看有没有新邮件，没有就安静退出（不记 runs）；有才完整同步 + 推送。"""
    if not os.path.exists(os.path.join(HERE, "token.json")):
        return
    import gmail_sync
    lock = gmail_lock(wait=False)
    if lock is None:          # 每小时那一轮正在同步
        return
    conn = connect()
    try:
        ids, latest = gmail_sync.new_message_ids(conn)
    except Exception as e:
        if not is_network_error(e):
            raise
        print(f"[gmail-poll] 网络不通，下一分钟再试（{e}）", file=sys.stderr)   # 不算崩溃：不触发 OnFailure 推送；断网久了整轮会报
        lock.close()
        return
    known = {r[0] for r in conn.execute("SELECT id FROM emails")}
    if not [i for i in ids if i not in known]:   # 没有新邮件：游标也往前挪，免得每分钟重扫同一段历史
        gmail_sync._kv(conn, "gmail_history_id", latest); conn.commit()
        lock.close()
        return
    lock.close()              # run_gmail 会自己再拿锁
    t0 = now()
    mail = run_gmail(conn)
    if mail:
        print("Gmail: 新邮件 %d 封，求职相关 %d，匹配 %d，未归类 %d" % (mail["seen"], mail["stored"], mail["matched"], mail["unmatched"]))
        notify_mail(conn, mail)
        notify_phone(conn, t0, [])   # 邮件补抓带进来的新职位；没有能显示的也要调用，还在等打分的要记下来


def notify_mail(conn, stats):
    """拒信 / 笔试 / 面试 / offer 推到手机。"""
    import gmail_sync, push
    items = (stats or {}).get("notable") or []
    if not items:
        return
    lines = []
    for cat, subject, job_id in items[:4]:
        who = ""
        if job_id:
            j = conn.execute("SELECT title, company FROM jobs WHERE id=?", (job_id,)).fetchone()
            who = f"{j['title']} @ {j['company']}" if j else ""
        lines.append(f"{STATUS_LABEL[cat]}：{who or subject}")
    title = {"offer": "收到 Offer 🎉", "interview": "面试邀请", "assessment": "笔试/测评"}.get(items[0][0], "申请有更新")
    url = f"/?job={items[0][2]}" if len(items) == 1 and items[0][2] else "/"
    try:
        push.send_all(conn, title, "\n".join(lines), url, urgency="high")
    except Exception as e:
        print(f"[push] {e}", file=sys.stderr)


HIGH_SCORE = 60   # 推送标题里"几个值得看"的分数线


# 推送里算作"新职位"的：网页「待处理」里现在能看到的（web.VIEWS["active"]，两边共用 db.ACTIVE_SQL）。
# 拒信补抓回来的职位入库就是 closed，不算；它已经在被拒那条推送里了。
NEW_SQL = ACTIVE_SQL
# 还没推送过的职位：这一轮入库的，加上以前推送时还在等打分、记在 kv.push_held 里的（JSON 数组，每项是 "id|created_at"，
# 带上 created_at 是因为合并后 id 会被复用）。
HELD_KEY = "(j.id || '|' || j.created_at)"
UNPUSHED_SQL = f"(j.created_at >= ? OR {HELD_KEY} IN (SELECT value FROM json_each((SELECT value FROM kv WHERE key='push_held'))))"


def count_new(conn, t0):
    return conn.execute(f"SELECT count(*) FROM jobs j WHERE {UNPUSHED_SQL} AND {NEW_SQL}", (t0,)).fetchone()[0]


def take_new(conn, t0):
    """取出这次要推送的职位，同时把还在等打分的记进 kv.push_held，等能显示了再推。
    两步在同一个写事务里：中间不会有职位刚好变成能显示、两边都漏掉。"""
    from score import RANK_SQL
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 按匹配分从高到低（等了太久还没打上分的排最前，不埋掉）
        rows = conn.execute(f"""SELECT j.id, j.title, j.company, j.llm_score FROM jobs j WHERE {UNPUSHED_SQL} AND {NEW_SQL}
                                ORDER BY {RANK_SQL} DESC NULLS FIRST, j.id DESC""", (t0,)).fetchall()
        shown = {r["id"] for r in rows}   # 两条查询之间跨过 90 分钟的：上面没取到，下面也要留住
        held = [r["k"] for r in conn.execute(f"SELECT j.id, {HELD_KEY} k FROM jobs j WHERE {UNPUSHED_SQL} AND {PENDING_SQL}", (t0,))
                if r["id"] not in shown]
        conn.execute("INSERT INTO kv (key, value) VALUES ('push_held', ?) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                     (json.dumps(held),))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return rows


def notify_phone(conn, t0, errors):
    """推到手机（Web Push）：有新职位列出前 3 个，点通知打开第一个；出错单独推一条。"""
    import push
    try:
        rows = take_new(conn, t0)   # 以这里查到的为准：count_new 之后状态可能刚被改过
        if rows:
            hi = sum(1 for r in rows if r["llm_score"] is None or r["llm_score"] >= HIGH_SCORE)
            lines = [(f"[{r['llm_score']}] " if r["llm_score"] is not None else "") + f"{r['title']} @ {r['company']}" for r in rows[:3]] \
                + ([f"…还有 {len(rows) - 3} 个"] if len(rows) > 3 else [])
            url = f"/?job={rows[0]['id']}" if len(rows) == 1 else "/"
            title = f"{len(rows)} 个新职位" + (f"（{hi} 个 {HIGH_SCORE} 分以上）" if hi < len(rows) else "")
            push.send_all(conn, title, "\n".join(lines), url, urgency="high")
        if errors:
            push.send_all(conn, "抓取出错", "\n".join(errors))
    except Exception as e:
        print(f"[push] {e}", file=sys.stderr)


def linkedin_due(conn, min_interval):
    """距离上次 LinkedIn 抓取不到 min_interval 分钟就跳过（防止手动连跑；定时器每小时触发，LinkedIn 每次都跑）。"""
    if not min_interval:
        return True
    r = conn.execute("SELECT (julianday('now') - julianday(max(started_at))) * 1440 FROM runs WHERE source='linkedin'").fetchone()
    return r[0] is None or r[0] >= min_interval


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["seek", "linkedin", "ats", "gmail"])
    ap.add_argument("--seek-days", type=float, default=3)
    ap.add_argument("--linkedin-window", choices=list(WINDOWS), default="24h")
    ap.add_argument("--linkedin-pages", type=int, default=8, help="每条搜索最多翻几页（实际按结果数决定）")
    ap.add_argument("--linkedin-max-new", type=int, default=40, help="每条搜索最多点开多少个新职位")
    ap.add_argument("--notify", action="store_true", help="跑完弹桌面通知（定时任务用）")
    ap.add_argument("--gmail-poll", action="store_true", help="只检查有没有新邮件，有才同步（每分钟的定时任务用）")
    ap.add_argument("--linkedin-min-interval", type=float, default=0, help="距上次 LinkedIn 抓取不到这么多分钟就跳过 LinkedIn")
    ap.add_argument("--ats-min-interval", type=float, default=ATS_MIN_INTERVAL, help="距上次官网职位抓取不到这么多分钟就跳过（--only ats 时不看）")
    a = ap.parse_args()
    if a.gmail_poll:
        return gmail_poll()
    conf = tomllib.load(open(rules.config_path("searches.toml"), "rb"))
    conn = connect()
    t0 = now()
    ing = Ingestor(conn)
    bg = None
    if a.only in (None, "seek", "linkedin", "ats"):   # 匹配分：后台边抓边打，新职位入库十几秒后就有分数
        try:
            import score
            bg = score.Background().start()
        except Exception as e:   # agy 不可用等：只是没有匹配分，不算抓取出错，下一轮再补
            print(f"[score] 跳过：{e}", file=sys.stderr)
    if a.only in (None, "seek"):
        print("SEEK: 看到 %d 条，新增 %d 条" % run_seek(conn, ing, conf, a.seek_days))
    if a.only in (None, "linkedin") and not linkedin_due(conn, a.linkedin_min_interval):
        print("LinkedIn: 距上次不到 %g 分钟，这次跳过" % a.linkedin_min_interval)
    elif a.only in (None, "linkedin"):
        print("LinkedIn: 看到 %d 条，新增 %d 条" % run_linkedin(conn, ing, conf, a.linkedin_window, a.linkedin_pages, a.linkedin_max_new))
    if a.only == "ats" or (a.only is None and ats_due(conn, a.ats_min_interval)):   # 不开浏览器，放哪都行；放在 SEEK / LinkedIn 之后
        print("官网职位: 看到 %d 条，新增 %d 条" % run_ats(conn, ing, conf))
    if a.only in (None, "seek"):   # 放在 LinkedIn 之后：两边共用一个浏览器 profile，不能同时开
        print("SEEK 官网链接：补上 %d 个" % resolve_seek_links(conn))
    if bg:   # 推送之前等后台打完：推送按匹配分挑前几个
        try:
            r = bg.finish()
            print("匹配分（agy）：打分 %d 个，失败 %d 个" % (r["scored"], r["failed"]))
        except Exception as e:
            print(f"[score] 出错：{e}", file=sys.stderr)
    mail = None
    if a.only in (None, "gmail"):   # 放在抓取之后：新抓到的职位也能被邮件匹配上
        mail = run_gmail(conn)
        if mail:
            print("Gmail: 新邮件 %d 封，求职相关 %d，匹配 %d，未归类 %d" % (mail["seen"], mail["stored"], mail["matched"], mail["unmatched"]))
    c = conn.execute("SELECT count(*) total, sum(filtered) filtered FROM jobs").fetchone()
    print(f"库里共 {c['total']} 个职位，其中被过滤 {c['filtered'] or 0} 个")
    # 只看这一轮：新增的待看职位数（见 NEW_SQL）、这一轮的错误
    new = count_new(conn, t0)
    errors = [f"{r['source']}: {r['error'].strip().splitlines()[-1]}"
              for r in conn.execute("SELECT source, error FROM runs WHERE started_at >= ? AND error IS NOT NULL", (t0,))]
    print(f"这一轮新增（待看）{new} 个")
    if a.notify and (new or errors):
        title = "抓取出错" if errors else f"新职位 {new} 个"
        body = "\n".join(errors) or "打开 http://127.0.0.1:8765 查看"
        subprocess.run(["notify-send", "-a", "auto job", "-u", "critical" if errors else "normal", title, body], check=False)
    if a.notify:
        notify_phone(conn, t0, errors)
        notify_mail(conn, mail)
    if errors:
        sys.exit(2)   # 已处理、已推送的错误；systemd 里 SuccessExitStatus=2，不触发 OnFailure（那个只管崩溃，退出码 1）


if __name__ == "__main__":
    main()
