"""核心测试（进 git，不依赖个人配置：有本机 filters.toml 时会读它，没有时退回 filters.example.toml）。

  python3 -m unittest test_core

覆盖 ARCHITECTURE.md 联动清单里要求的"预期结果"。每个测试都要在对应的 bug 回来时失败（写测试时逐个验证过）。
"""
import json, os, shutil, sqlite3, tempfile, threading, time, unittest

_TMP = tempfile.mkdtemp()
os.environ["AUTO_JOB_DB"] = os.path.join(_TMP, "core.db")          # 必须在 import db 之前
os.environ["AUTO_JOB_BLOCKED"] = os.path.join(_TMP, "blocked.json")

import db, gmail_sync, score
from db import connect, next_status
from ingest import Ingestor, merge_jobs


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)


def post(**kw):
    p = {"source": "seek", "source_id": "1", "search": "t", "url": "https://au.seek.com/job/1", "title": "AI Engineer",
         "company": "Acme Pty Ltd", "location": "Melbourne VIC", "description": "Build LLM agents in Python. " * 20,
         "posted_at": "2026-11-27T00:00:00Z"}
    p.update(kw)
    return p


def other_post(n):
    return post(source_id=str(n), url=f"https://au.seek.com/job/{n}", company=f"Other{n} Co", title=f"Role {n}",
                description=f"Totally different job number {n}. " * 30)


class StatusRules(unittest.TestCase):
    """db.next_status 和 db.EMAIL_STATUSES：ARCHITECTURE.md 5.1 / 5.2。"""
    CASES = [  # (当前状态, 邮件说明的状态, 预期新状态；None = 不变)
        ("new", "applied", "applied"), ("skipped", "applied", "applied"), ("applied", "applied", None),
        ("applied", "assessment", "assessment"), ("assessment", "interview", "interview"),
        ("new", "closed", "closed"), ("applied", "closed", "closed"), ("interview", "closed", None),
        ("assessment", "closed", None), ("closed", "interview", "interview"), ("closed", "applied", "applied"),
        ("interview", "rejected", "rejected"), ("new", "rejected", "rejected"), ("offer", "rejected", None),
        ("rejected", "rejected", None), ("rejected", "interview", None), ("rejected", "applied", None),
        ("applied", "offer", "offer"), ("interview", "assessment", None), ("new", None, None), ("new", "viewed", None),
    ]

    def test_table(self):
        for cur, target, want in self.CASES:
            self.assertEqual(next_status(cur, target), want, (cur, target))

    def test_email_statuses(self):
        self.assertEqual(set(db.EMAIL_STATUSES), {"applied", "assessment", "interview", "offer", "rejected", "closed"})
        self.assertEqual(set(db.STATUS_LABEL), set(db.STATUSES))

    def test_apply_email_moves_status_and_links(self):
        """apply_email（自动同步、邮件补抓、网页手动关联都调用它）：状态按 next_status 变，邮件挂上，时间线记一条。"""
        c = connect(":memory:"); Ingestor(c).add(post())
        for source in ("email", "manual"):
            c.execute("UPDATE jobs SET status='applied'")
            c.execute("INSERT OR REPLACE INTO emails (id, state, created_at) VALUES ('m', 'unmatched', 't')")
            self.assertEqual(gmail_sync.apply_email(c, "m", 1, "closed", "subj", source=source), "closed")
            self.assertEqual(c.execute("SELECT status FROM jobs").fetchone()[0], "closed")
            self.assertEqual(tuple(c.execute("SELECT job_id, state FROM emails").fetchone()), (1, "matched"))
            ev = c.execute("SELECT status, source FROM events ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(tuple(ev), ("closed", source))
            c.execute("UPDATE jobs SET status='interview'")
            self.assertIsNone(gmail_sync.apply_email(c, "m", 1, "closed", "subj", source=source))
            self.assertEqual(c.execute("SELECT status FROM jobs").fetchone()[0], "interview")
            self.assertIsNone(c.execute("SELECT status FROM events ORDER BY id DESC LIMIT 1").fetchone()[0])


class ScoreOne(unittest.TestCase):
    """score.score_one 怎么调 agy_api。不调用真的 agy。"""
    ROW = {"id": 7, "title": "AI Engineer", "company": "Acme", "location": "Melbourne", "wa": None, "salary": None,
           "jd": "Build RAG systems."}
    GOOD = {"score": 120, "track": "ai", "reason": "r", "gaps_minor": [], "gaps_major": [], "red_flags": []}

    def setUp(self):
        self._orig = score.agy_api.generate_json, score._rules
        self.calls = []
        score._rules = lambda: "RULES AND RESUME"

    def tearDown(self):
        score.agy_api.generate_json, score._rules = self._orig

    def fake(self, reply):
        def f(prompt, **kw):
            self.calls.append((prompt, kw))
            if isinstance(reply, Exception):
                raise reply
            return reply
        score.agy_api.generate_json = f

    def test_rules_are_system_and_job_is_prompt(self):
        self.fake(dict(self.GOOD))
        jid, out, err = score.score_one(self.ROW)
        prompt, kw = self.calls[0]
        self.assertEqual((jid, err), (7, None))
        self.assertEqual(kw["system"], "RULES AND RESUME")
        self.assertNotIn("RULES AND RESUME", prompt)
        self.assertIn("AI Engineer", prompt)
        self.assertIn("Build RAG systems.", prompt)
        self.assertEqual(kw["schema"], score.SCHEMA)
        self.assertEqual(kw["project"], "auto-job")
        self.assertEqual(out["score"], 100)   # 截到 0-100

    def test_bad_track_is_failure(self):
        self.fake(dict(self.GOOD, track="nope"))
        self.assertIsNone(score.score_one(self.ROW)[1])

    def test_agy_error_is_failure(self):
        self.fake(score.agy_api.AgyError("超时（240s）"))
        _, out, err = score.score_one(self.ROW)
        self.assertIsNone(out)
        self.assertIn("超时", err)


class BackgroundScorer(unittest.TestCase):
    """score.Background。不调用真的 agy。"""

    def setUp(self):
        self.c = connect()
        for t in ("search_hits", "filter_results", "postings", "events", "dup_candidates", "jobs"):
            self.c.execute(f"DELETE FROM {t}")
        self.c.commit()
        self._orig = score.score_one, score.check, score.Background.POLL
        score.score_one = lambda r: (r["id"], {"score": 70, "track": "ai", "reason": "r", "gaps_minor": [], "gaps_major": [],
                                               "red_flags": []}, None)
        score.check = lambda: None

    def tearDown(self):
        score.score_one, score.check, score.Background.POLL = self._orig

    def unscored(self):
        return self.c.execute("SELECT count(*) FROM jobs WHERE llm_score IS NULL").fetchone()[0]

    def test_scores_while_scraping(self):
        """抓取还没结束时进来的职位，在 finish() 之前就有分数。"""
        score.Background.POLL = 0.2
        bg = score.Background().start()
        Ingestor(self.c).add(post()); self.c.commit()
        for _ in range(50):
            if not self.unscored():
                break
            time.sleep(0.1)
        self.assertEqual(self.unscored(), 0, "抓取期间没有打分")
        self.assertEqual(bg.finish(), {"scored": 1, "failed": 0})

    def test_final_scan_after_stop(self):
        """最后一刻进来的职位（后台最后一次检查之后）：finish() 时还要再查一遍。"""
        score.Background.POLL = 3600   # 保证中间不会有常规检查
        bg = score.Background().start()
        time.sleep(0.3)                 # 第一次检查已经做完
        Ingestor(self.c).add(post()); self.c.commit()
        self.assertEqual(bg.finish(), {"scored": 1, "failed": 0})
        self.assertEqual(self.unscored(), 0)

    def test_reused_job_id_not_overwritten(self):
        """打分期间职位被合并删掉、id 被新职位复用：旧分数不能写到新职位上。"""
        ing = Ingestor(self.c)
        ing.add(post()); ing.add(other_post(2)); self.c.commit()          # job 1、2
        old = self.c.execute("SELECT * FROM jobs WHERE id=2").fetchone()   # 打分开始时读到的 job 2
        merge_jobs(self.c, 1, 2); self.c.commit()
        time.sleep(1.1)                                                     # created_at 精确到秒
        ing.add(other_post(3)); self.c.commit()
        self.assertEqual(self.c.execute("SELECT max(id) FROM jobs").fetchone()[0], 2)   # SQLite 复用了 id 2
        _, out, err = score.score_one(old)
        self.assertFalse(score._save(self.c, old, out, err))
        self.assertIsNone(self.c.execute("SELECT llm_score FROM jobs WHERE id=2").fetchone()[0])


class ConcurrentWrite(unittest.TestCase):
    """Ingestor.add：另一个连接正占着写锁时要等它释放，而不是立刻报 database is locked。"""

    def test_add_waits_for_other_writer(self):
        path = os.path.join(_TMP, "concurrent.db")
        c = connect(path); ing = Ingestor(c)
        ing.add(post()); c.commit()
        before = c.execute("SELECT last_seen FROM postings").fetchone()[0]
        other = sqlite3.connect(path, timeout=30, check_same_thread=False)
        other.execute("BEGIN IMMEDIATE"); other.execute("UPDATE kv SET value=value")   # 现在别人占着写锁
        released = threading.Event()
        threading.Thread(target=lambda: (time.sleep(1.6), released.set(), other.commit())).start()
        time.sleep(1.1)                                       # last_seen 精确到秒，保证能看出更新；此时锁还被占着
        self.assertFalse(released.is_set())
        self.assertEqual(ing.add(post()), "seen")             # 已见帖子：先读再写 last_seen。以前这里立刻抛 locked
        c.commit()
        self.assertTrue(released.is_set())                    # 确实是等对方放锁之后才写进去的
        self.assertNotEqual(c.execute("SELECT last_seen FROM postings").fetchone()[0], before)


class PushNewJobs(unittest.TestCase):
    """推送里的"新职位"只算网页「新」那一栏的：拒信补抓回来、入库就是 closed 的职位不算（以前会推"1 个新职位"但网页里找不到）。"""

    def test_closed_job_from_email_not_pushed_as_new(self):
        import run, web
        from unittest import mock
        self.assertEqual(run.NEW_SQL, web.VIEWS["active"])   # 两边要一致，否则推送和网页又对不上
        c = connect(os.path.join(_TMP, "push.db")); ing = Ingestor(c)
        t0 = db.now()
        ing.add(post(source_id="90", url="https://au.seek.com/job/90", company="Live Co", title="AI Engineer")); c.commit()
        ing.add(post(source_id="91", url="https://au.seek.com/job/91", company="Rejected Co", title="ML Engineer",
                     description="Different job entirely. " * 30)); c.commit()
        c.execute("UPDATE jobs SET llm_score=70")   # 打上分的才显示 / 推送
        c.execute("UPDATE jobs SET status='closed' WHERE company='Rejected Co'"); c.commit()
        self.assertEqual(run.count_new(c, t0), 1)
        with mock.patch("push.send_all") as send:
            run.notify_phone(c, t0, [])
        title, body = send.call_args.args[1:3]
        self.assertTrue(title.startswith("1 个新职位"))
        self.assertIn("Live Co", body)
        self.assertNotIn("Rejected Co", body)
        c.execute("UPDATE jobs SET status='closed'"); c.commit()
        with mock.patch("push.send_all") as send:
            run.notify_phone(c, t0, [])
        send.assert_not_called()


class HideUnscored(unittest.TestCase):
    """还在等打分的职位先不显示、不推送；但不能一直藏着，也不能漏推。"""

    def setUp(self):
        self.path = os.path.join(_TMP, f"hide-{self.id()}.db")
        self.c = connect(self.path)
        self.ing = Ingestor(self.c)

    def tearDown(self):
        self.c.close()

    def add(self, n, minutes_ago=0, **cols):
        self.ing.add(other_post(n))
        jid = self.c.execute("SELECT max(id) FROM jobs").fetchone()[0]
        cols["created_at"] = self.ago(minutes_ago)
        cols["filtered"] = cols.get("filtered", 0)
        self.c.execute(f"UPDATE jobs SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), jid))
        self.c.commit()
        return jid

    @staticmethod
    def ago(minutes):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))

    def push(self, t0):
        """跑一次推送，返回推送的 (标题, 正文)，没推就是 None。"""
        import run
        from unittest import mock
        with mock.patch("push.send_all") as send:
            run.notify_phone(self.c, t0, [])
        return send.call_args.args[1:3] if send.called else None

    def test_list_and_badge(self):
        import web
        W = db.SCORE_WAIT_MIN
        cases = [   # (说明, 入库多少分钟前, 列, 待处理里该不该显示)
            ("刚入库、没分", 0, {}, False),
            ("等了很久但没到时间", W - 2, {}, False),
            ("等太久了还没分：照样显示", W + 2, {}, True),
            ("刚入库、有分", 0, {"llm_score": 50}, True),
            ("0 分也算有分", 0, {"llm_score": 0}, True),
            ("没分，但手动放行了", 0, {"filter_override": 1}, True),
            ("没分，但标了想投", 0, {"status": "shortlisted"}, True),
            ("有分，但被过滤了", 0, {"llm_score": 50, "filtered": 1}, False),
            ("有分，但已经不投", 0, {"llm_score": 50, "status": "skipped"}, False),
        ]
        want = {}
        for n, (name, ago, cols, shown) in enumerate(cases, 100):
            want[self.add(n, ago, **cols)] = (name, shown)
        got = {j["id"] for j in web.list_jobs(self.c, "active", "", "")}
        for jid, (name, shown) in want.items():
            with self.subTest(name):
                self.assertEqual(jid in got, shown)
        self.assertEqual(web.summary(self.c)["views"]["active"], len(got))   # 标签上的数字和列表一致
        self.assertEqual({j["id"] for j in web.list_jobs(self.c, "all", "", "")}, set(want))   # 「全部」里都还在
        waiting = {r["id"] for r in score._rows(self.c, "pending")}
        self.assertTrue({j for j, (n, _) in want.items() if n.startswith("刚入库、没分")} <= waiting)   # 藏着的照样要打分

    def test_late_score_is_pushed_once(self):
        t0 = self.ago(1)
        jid = self.add(200)
        self.assertIsNone(self.push(t0))                       # 第一轮打分失败：不显示，也不推
        t1 = self.ago(-1)                                      # 下一轮开始得比入库晚
        self.assertIsNone(self.push(t1))                       # 还没打上：继续记着
        self.c.execute("UPDATE jobs SET llm_score=80 WHERE id=?", (jid,)); self.c.commit()
        title, body = self.push(t1)
        self.assertTrue(title.startswith("1 个新职位"))
        self.assertIn("Other200 Co", body)
        self.assertIsNone(self.push(t1))                       # 只推一次

    def test_never_scored_is_pushed_after_wait(self):
        jid = self.add(210)
        self.assertIsNone(self.push(self.ago(1)))
        t1 = self.ago(-1)
        old = self.ago(db.SCORE_WAIT_MIN + 1)                  # 时间过去了：created_at 和记下的键一起改
        self.c.execute("UPDATE jobs SET created_at=? WHERE id=?", (old, jid))
        self.c.execute("UPDATE kv SET value=? WHERE key='push_held'", (f'["{jid}|{old}"]',)); self.c.commit()
        self.assertIn("Other210 Co", self.push(t1)[1])
        self.assertIsNone(self.push(t1))

    def test_held_job_dropped_when_no_longer_pending(self):
        jid = self.add(220)
        self.assertIsNone(self.push(self.ago(1)))
        self.c.execute("UPDATE jobs SET status='closed', llm_score=80 WHERE id=?", (jid,)); self.c.commit()
        t1 = self.ago(-1)
        self.assertIsNone(self.push(t1))
        self.assertEqual(self.c.execute("SELECT value FROM kv WHERE key='push_held'").fetchone()[0], "[]")

    def test_reused_id_not_pushed_as_held(self):
        jid = self.add(230)
        self.assertIsNone(self.push(self.ago(1)))
        self.c.execute("UPDATE jobs SET created_at=?, llm_score=80 WHERE id=?", (self.ago(30), jid)); self.c.commit()   # 同一个 id，另一个职位
        self.assertIsNone(self.push(self.ago(-1)))


if __name__ == "__main__":
    unittest.main()


class NetworkBlips(unittest.TestCase):
    """短暂断网（2026-12-05 断了几分钟，整轮三个来源全报错、LinkedIn 被当成登录失效、每分钟的邮件检查崩溃推送）：
    等网络恢复后重试，不报错；一直不通才报「网络不通」。"""

    def setUp(self):
        import run
        from unittest import mock
        self.run, self.mock = run, mock
        self.c = connect(os.path.join(_TMP, f"net_{self._testMethodName}.db"))
        self.ing = Ingestor(self.c)
        run._net_gave_up = False
        self.addCleanup(setattr, run, "_net_gave_up", False)

    def dns_fail(self):
        import socket, urllib.error
        try:
            try:
                raise socket.gaierror(-3, "Temporary failure in name resolution")
            except OSError as e:
                raise urllib.error.URLError(e)
        except urllib.error.URLError as e:
            return e

    def last_run(self, source):
        return self.c.execute("SELECT * FROM runs WHERE source=? ORDER BY id DESC LIMIT 1", (source,)).fetchone()

    def test_is_network_error(self):
        import urllib.error, io
        r = self.run
        self.assertTrue(r.is_network_error(self.dns_fail()))
        self.assertTrue(r.is_network_error(TimeoutError("The read operation timed out")))
        self.assertTrue(r.is_network_error(ConnectionResetError()))
        try:   # 包在别的异常里（gmail.get 等）也要认出来
            try:
                raise self.dns_fail()
            except Exception as e:
                raise RuntimeError("wrapped") from e
        except RuntimeError as e:
            self.assertTrue(r.is_network_error(e))
        self.assertFalse(r.is_network_error(urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO())))   # 服务器回了错误：不是断网
        self.assertFalse(r.is_network_error(ValueError("bad json")))
        self.assertFalse(r.is_network_error(KeyError("data")))

    def test_seek_retries_search_after_network_error(self):
        m, r = self.mock, self.run
        calls = []
        def search(name, params, days, known):
            calls.append(name)
            yield post(source_id=f"{name}-1", url=f"https://au.seek.com/job/{name}1", company=f"{name} Co", title="AI Engineer")
            if len(calls) == 1:
                raise self.dns_fail()
            yield post(source_id=f"{name}-2", url=f"https://au.seek.com/job/{name}2", company=f"{name}2 Co", title="ML Engineer",
                       description="Another different job. " * 30)
        conf = {"seek": [{"name": "a", "params": {}}, {"name": "b", "params": {}}]}
        with m.patch("seek.search", search), m.patch.object(r, "wait_for_network", return_value=True) as w:
            seen, new = r.run_seek(self.c, self.ing, conf, 3)
        row = self.last_run("seek")
        self.assertIsNone(row["error"])
        self.assertEqual(calls, ["a", "a", "b"])
        self.assertEqual((seen, new), (4, 4))   # 重试时 a-1 又出现一次，不重复计数
        self.assertEqual(row["seen"], 4)
        self.assertEqual(w.call_count, 2)   # 开始前一次、出错后一次

    def test_seek_other_errors_not_retried(self):
        m, r = self.mock, self.run
        calls = []
        def search(name, params, days, known):
            calls.append(name); raise KeyError("data")
            yield
        with m.patch("seek.search", search), m.patch.object(r, "wait_for_network", return_value=True):
            r.run_seek(self.c, self.ing, {"seek": [{"name": "a", "params": {}}]}, 3)
        self.assertEqual(calls, ["a"])
        self.assertIn("KeyError", self.last_run("seek")["error"])

    def test_network_down_whole_wait(self):
        m, r = self.mock, self.run
        with m.patch.object(r, "net_ok", return_value=False) as ok, m.patch.object(r, "NET_WAIT", 0), m.patch("seek.search") as s:
            self.assertEqual(r.run_seek(self.c, self.ing, {"seek": [{"name": "a", "params": {}}]}, 3), (0, 0))
            s.assert_not_called()
            self.assertTrue(self.last_run("seek")["error"].startswith("网络不通"))
            self.assertTrue(r._net_gave_up)
        with m.patch.object(r, "net_ok", side_effect=[False, False, True]), m.patch.object(r, "NET_WAIT", 60), \
             m.patch.object(r, "time") as t:   # 已经放弃过：这一轮后面不再等
            t.monotonic.return_value = 0
            self.assertFalse(r.wait_for_network("x"))
            t.sleep.assert_not_called()
        r._net_gave_up = False
        with m.patch.object(r, "net_ok", side_effect=[False, False, True]), m.patch.object(r, "time") as t:
            t.monotonic.return_value = 0
            self.assertTrue(r.wait_for_network("x"))
            self.assertEqual(t.sleep.call_count, 2)

    def fake_proc(self, code, lines=()):
        p = self.mock.MagicMock()
        p.stdout = iter(lines); p.wait.return_value = code
        return p

    def test_linkedin_exit3_while_offline_is_not_login_failure(self):
        m, r = self.mock, self.run
        line = json.dumps(post(source="linkedin", source_id="li1", url="https://www.linkedin.com/jobs/view/1/"))
        conf = {"linkedin": [{"name": "x"}]}
        procs = [self.fake_proc(3), self.fake_proc(0, [line])]
        with m.patch.object(r, "wait_for_network", return_value=True), m.patch.object(r, "net_ok", side_effect=[False, True]), \
             m.patch("subprocess.Popen", side_effect=procs), m.patch.object(r, "run_linkedin_guest") as guest:
            self.assertEqual(r.run_linkedin(self.c, self.ing, conf, "24h", 1, 1), (1, 1))
            guest.assert_not_called()
        self.assertIsNone(self.last_run("linkedin")["error"])
        # 一直不通：报网络不通，不提示重新登录，也不去试不登录模式
        with m.patch.object(r, "wait_for_network", side_effect=[True, False]), m.patch.object(r, "net_ok", return_value=False), \
             m.patch("subprocess.Popen", side_effect=[self.fake_proc(3)]), m.patch.object(r, "run_linkedin_guest") as guest:
            r.run_linkedin(self.c, self.ing, conf, "24h", 1, 1)
            guest.assert_not_called()
        self.assertTrue(self.last_run("linkedin")["error"].startswith("网络不通"))
        # 网络是通的：照旧当登录失效，用不登录模式
        with m.patch.object(r, "wait_for_network", return_value=True), m.patch.object(r, "net_ok", return_value=True), \
             m.patch("subprocess.Popen", side_effect=[self.fake_proc(3)]), \
             m.patch.object(r, "run_linkedin_guest", return_value=(0, 0, None)) as guest:
            r.run_linkedin(self.c, self.ing, conf, "24h", 1, 1)
            guest.assert_called_once()
        self.assertIn("登录模式不可用", self.last_run("linkedin")["error"])

    def test_gmail_retries_after_network_error(self):
        m, r = self.mock, self.run
        stats = {"seen": 1, "stored": 0, "matched": 0, "unmatched": 0}
        with m.patch.object(r.os.path, "exists", return_value=True), m.patch.object(r, "gmail_lock"), \
             m.patch.object(r, "wait_for_network", return_value=True), \
             m.patch("gmail_sync.sync", side_effect=[self.dns_fail(), dict(stats)]) as sync, \
             m.patch("email_lookup.run", return_value={"tried": 0, "matched": 0}):
            self.assertIsNotNone(r.run_gmail(self.c))
            self.assertEqual(sync.call_count, 2)
        self.assertIsNone(self.last_run("gmail")["error"])

    def test_gmail_poll_offline_exits_quietly(self):
        m, r = self.mock, self.run
        lock = m.MagicMock()
        with m.patch.object(r.os.path, "exists", return_value=True), m.patch.object(r, "gmail_lock", return_value=lock), \
             m.patch("gmail_sync.new_message_ids", side_effect=self.dns_fail()), m.patch.object(r, "run_gmail") as rg:
            r.gmail_poll()   # 不抛异常 = 退出码 0，不触发 OnFailure 推送
            rg.assert_not_called()
        lock.close.assert_called_once()
        with m.patch.object(r.os.path, "exists", return_value=True), m.patch.object(r, "gmail_lock", return_value=lock), \
             m.patch("gmail_sync.new_message_ids", side_effect=KeyError("historyId")):
            with self.assertRaises(KeyError):   # 别的错误照旧崩溃、推送
                r.gmail_poll()


class EmailRejectRules(unittest.TestCase):
    """拒信措辞：假设语气（If you're not selected…）不算被拒，真拒信照样认得出。"""

    def check(self, subject, body, want):
        import gmail_sync
        self.assertEqual(gmail_sync.classify_rules("no-reply@ashbyhq.com", subject, body)[0], want, body)

    def test_acknowledgement_with_conditional_is_applied(self):
        self.check("Thank you Sam for applying to Acme!", "We have received your application. Our team will review your application and "
                   "will be in touch if your qualifications match. If you're not selected for an interview, keep an eye on our careers page.", "applied")
        self.check("Thank you for applying to Acme", "If you are not selected for this position, keep an eye on our jobs page.", "applied")
        self.check("Application received", "Should your application be unsuccessful, we will keep your details on file.", "applied")

    def test_real_rejections(self):
        self.check("Update on your application", "After careful consideration, we will not be progressing with your application.", "rejected")
        self.check("Your application", "Unfortunately you have not been selected for this role.", "rejected")
        # 前一句有 if，后一句才是拒绝：不跨句子，照样算被拒
        self.check("Your application", "If you have any questions, contact us. We regret to inform you that you were unsuccessful.", "rejected")


class Referrals(unittest.TestCase):
    """找内推：大厂名单（完整匹配、网页增删）、联系人按公司记、5 天没回提示跟进、列表 / 详情带上这些。"""

    def setUp(self):
        import referral, web
        self.r, self.web = referral, web
        self.c = connect(os.path.join(_TMP, f"ref_{self._testMethodName}.db"))

    def test_big_companies_match_whole_name(self):
        t = self.r.big_table(self.c)
        for n in ["Kmart Australia Limited", "CommBank", "Commonwealth Bank of Australia", "PwC Australia", "Westpac Group",
                  "Amazon Web Services (AWS)", "Chemist Warehouse", "Deloitte", "Australia and New Zealand Banking Group Limited"]:
            self.assertTrue(self.r.is_big(t, n), n)
        for n in ["Bendigo Kangan Institute", "Lawson Delaney", "CyberCX, Part of Accenture", "Target Recruitment", ""]:
            self.assertFalse(self.r.is_big(t, n), n)   # 只是包含大厂的词，不算

    def test_big_overrides(self):
        self.r.set_big(self.c, "Heidi Health Pty Ltd", True)
        self.r.set_big(self.c, "Deloitte Australia", False)
        t = self.r.big_table(self.c)
        self.assertTrue(self.r.is_big(t, "Heidi Health"))
        self.assertFalse(self.r.is_big(t, "Deloitte"))
        o = self.r.overrides_list(self.c)
        self.assertEqual((o["added"], o["removed"]), (["Heidi Health Pty Ltd"], ["Deloitte"]))
        self.r.set_big(self.c, "Deloitte", True)   # 恢复
        self.assertTrue(self.r.is_big(self.r.big_table(self.c), "Deloitte Australia"))
        self.assertEqual(self.r.overrides_list(self.c)["removed"], [])
        self.r.set_big(self.c, "Heidi Health", False)   # 自己加的去掉：不留「不算大厂」记录
        self.assertEqual(self.r.overrides_list(self.c), {"added": [], "removed": [], "seed": len(self.r.BIG_SEED)})

    def test_referrals_shared_by_company_and_followup(self):
        a = self.r.save(self.c, {"company": "Kmart Australia Limited", "name": "Alex", "contacted_at": "2026-01-01"})
        self.r.save(self.c, {"company": "Kmart", "name": "Sam"})                      # 今天联系的
        self.assertEqual([x["name"] for x in self.r.list_for(self.c, "KMART AUSTRALIA")], ["Sam", "Alex"])   # 同一家公司共用
        self.assertEqual([x["due"] for x in self.r.list_for(self.c, "Kmart")], [False, True])   # 联系了很久没回：该跟进
        self.assertEqual(self.r.summary(self.c)["kmart"], {"n": 2, "due": 1, "referred": 0})
        b = self.r.save(self.c, {"id": a["id"], "name": "Alex", "status": "referred"})   # 改状态不动联系日期
        self.assertEqual((b["status"], b["contacted_at"], b["due"]), ("referred", "2026-01-01T00:00:00Z", False))
        self.assertEqual(self.r.summary(self.c)["kmart"], {"n": 2, "due": 0, "referred": 1})
        with self.assertRaises(ValueError):
            self.r.save(self.c, {"company": "Kmart", "name": "X", "status": "ghosted"})
        with self.assertRaises(ValueError):
            self.r.save(self.c, {"company": "Kmart", "name": ""})
        self.assertIsNone(self.r.save(self.c, {"id": 999, "name": "Nobody"}))
        self.assertTrue(self.r.delete(self.c, a["id"]))
        self.assertEqual(len(self.r.list_for(self.c, "Kmart")), 1)

    def test_web_lists_big_and_referrals(self):
        ing = Ingestor(self.c)
        ing.add(post(company="Kmart Australia Limited")); ing.add(other_post(2)); self.c.commit()
        self.c.execute("UPDATE jobs SET llm_score=50")   # 打过分才在待处理里显示
        self.c.commit()
        self.r.save(self.c, {"company": "Kmart", "name": "Alex"})
        jobs = {j["company"]: j for j in self.web.list_jobs(self.c, "all", "", "")}
        self.assertTrue(jobs["Kmart Australia Limited"]["big"])
        self.assertEqual(jobs["Kmart Australia Limited"]["ref"], {"n": 1, "due": 0, "referred": 0})
        self.assertFalse(jobs["Other2 Co"]["big"])
        self.assertIsNone(jobs["Other2 Co"]["ref"])
        d = self.web.job_detail(self.c, jobs["Kmart Australia Limited"]["id"])
        self.assertTrue(d["job"]["big"])
        self.assertEqual([x["name"] for x in d["referrals"]], ["Alex"])


class OfficialSites(unittest.TestCase):
    """公司官网招聘系统（ats.py）：链接认得出、地点筛得对、入库和 SEEK 去重、单家出错 / 断网不拖垮整轮、断网时不把公司记成"没有招聘页"。"""

    def setUp(self):
        import ats, run
        from unittest import mock
        self.ats, self.run, self.mock = ats, run, mock
        self.c = connect(os.path.join(_TMP, f"ats_{self._testMethodName}.db"))
        self.ing = Ingestor(self.c)
        self.cfg = ats.config({}) | {"max_age_days": 0}   # 下面的假职位日期是写死的；只看发布时间的测试单独开
        run._net_gave_up = False
        self.addCleanup(setattr, run, "_net_gave_up", False)

    def test_parse_url(self):
        cases = {
            "https://jobs.ashbyhq.com/upguard/ccdea9f7/application?utm_source=x": ("ashby", "upguard"),
            "https://job-boards.anz.greenhouse.io/octopusdeploy/jobs/4008870201?gh_src=x": ("greenhouse", "octopusdeploy"),
            "https://boards.greenhouse.io/embed/job_app?for=canva&token=1": ("greenhouse", "canva"),
            "https://jobs.lever.co/myob-2/812b380b/apply?lever-source=LinkedIn": ("lever", "myob-2"),
            "https://jobs.smartrecruiters.com/OFX1/744000163804619-principal": ("smartrecruiters", "OFX1"),
            "https://apply.workable.com/andromeda-robotics/j/27F20D0979/": ("workable", "andromeda-robotics"),
            "https://apply.workable.com/j/27F20D0979/apply": None,   # 只有职位号，看不出公司
            "https://dyflex.breezy.hr/p/869bbbe954bd-senior": ("breezy", "dyflex"),
            "https://skillfield.bamboohr.com/careers/103?source=LinkedIn": ("bamboohr", "skillfield"),
            "https://magentus.teamtailor.com/jobs/8797163-senior": ("teamtailor", "magentus"),
            "https://reagroup.wd3.myworkdayjobs.com/reacareers/job/Richmond/Staff_R1?source=LinkedIn": ("workday", "reagroup.wd3.myworkdayjobs.com/reagroup/reacareers"),
            "https://latitudefinancial.wd3.myworkdayjobs.com/en-US/careers/details/Lead-Engineer_R8075": ("workday", "latitudefinancial.wd3.myworkdayjobs.com/latitudefinancial/careers"),
            "https://wd1.myworkdaysite.com/recruiting/ssctech/SSCTechnologies/job/Sydney/SRE_R47359": ("workday", "wd1.myworkdaysite.com/ssctech/SSCTechnologies"),
            "https://ebuu.fa.ap1.oraclecloud.com/hcmUI/CandidateExperience/en/job/73823/?utm_medium=jobshare": ("oracle", "ebuu.fa.ap1.oraclecloud.com/CX_1"),
            "https://x.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_9/job/12/": ("oracle", "x.fa.ocs.oraclecloud.com/CX_9"),
            "https://careers.pageuppeople.com/772/cw/en/job/508544/senior": ("pageup", "772"),
            "https://secure.dc2.pageuppeople.com/apply/533/gateway/Default.aspx?c=apply": ("pageup", "533"),
            "https://ats.rippling.com/amber/jobs/c4e2da34?jobSite=LinkedIn": ("rippling", "amber"),
            "https://ats.rippling.com/en-GB/loam-bio/jobs/38231c79": ("rippling", "loam-bio"),
            "https://www.amazon.jobs/jobs/10456239/applied-science-intern?cmpid=x": ("amazon", "AUS"),
            "https://grnh.se/y415sjc38us": None,                              # 短链接：要发请求才认得出（resolve_greenhouse）
            "https://cribl.io/job-detail/?gh_jid=6227072004": None,           # 公司自己域名：同上
            "https://neara.com/company/careers?ashby_jid=7e8276c4": None,   # Ashby 挂在自己域名下：看不出代号
            "https://au.seek.com/job/1": None,
            "not a url": None,
        }
        for u, want in cases.items():
            self.assertEqual(self.ats.parse_url(u), want, u)

    def test_location(self):
        w = lambda **j: self.ats.want_location({"title": "Engineer", **j}, self.cfg)
        self.assertTrue(w(location="Richmond, Melbourne VIC"))
        self.assertTrue(w(location="AU - Sydney; AU - Melbourne"))
        self.assertTrue(w(location="Australia"))                          # 没写城市：可能在墨尔本，要
        self.assertTrue(w(location="Mulgrave", country="AU"))             # 只写郊区名
        self.assertTrue(w(location="Sydney, NSW, Australia", remote=True))
        self.assertTrue(w(location="Australia - Remote"))
        self.assertTrue(w(location="Remote - APAC", remote=True))
        self.assertTrue(w(location="", title="AI Engineer - Remote (ANZ)"))   # BambooHR：地区只在职位名里
        self.assertFalse(w(location="Sydney, NSW, Australia"))            # 澳洲其他城市、不远程
        self.assertFalse(w(location="Brisbane City, QLD", country="AU"))
        self.assertFalse(w(location="Remote", country="United States", remote=True))
        self.assertFalse(w(location="London, United Kingdom"))
        self.assertIsNone(w(location="", country=None))                  # 还不知道：等详情

    def board(self, ats="ashby", board="acme", company="Acme Pty Ltd"):
        self.ats.add_board(self.c, ats, board, company, "manual")
        return self.c.execute("SELECT * FROM ats_boards WHERE ats=? AND board=?", (ats, board)).fetchone()

    def jobs(self):
        desc = "Build LLM agents in Python. " * 20
        return [
            {"id": "1", "title": "AI Engineer", "location": "Melbourne, VIC", "url": "https://jobs.ashbyhq.com/acme/1",
             "apply_url": "https://jobs.ashbyhq.com/acme/1/application", "posted_at": "2026-12-01T00:00:00Z", "description": desc},
            {"id": "2", "title": "Account Executive", "location": "Melbourne, VIC", "url": "u2", "description": "Sell things. " * 30},   # 职位名不要
            {"id": "3", "title": "Software Engineer", "location": "Sydney, NSW", "url": "u3", "description": "Other " * 30},           # 地点不要
        ]

    def test_rate_limited_details_wait_for_next_round(self):
        # 拉详情被限流（重试过还是 429）：这家剩下的新职位这一轮不再拉详情、不入库，下一轮还能拉到
        import urllib.error
        self.board("smartrecruiters", "acme")
        jobs = [{"id": str(i), "title": "AI Engineer", "location": "Melbourne, VIC", "url": f"u{i}", "description": "x " * 50} for i in range(5)]
        calls = []
        def limited(j):
            calls.append(j["id"])
            raise urllib.error.HTTPError("u", 429, "Too Many Requests", None, None)
        with self.mock.patch.dict(self.ats.FETCH, {"smartrecruiters": lambda board: iter([dict(j) for j in jobs])}), \
             self.mock.patch.dict(self.ats.DETAIL, {"smartrecruiters": lambda j, b: limited(j)}), \
             self.mock.patch.object(self.ats.time, "sleep"):
            self.assertEqual(self.ats.crawl(self.c, self.ing, self.cfg)[:3], (0, 0, 0))
            self.assertEqual(calls, ["0"])   # 第一个被限流后不再请求
            with self.mock.patch.dict(self.ats.DETAIL, {"smartrecruiters": lambda j, b: None}):
                self.assertEqual(self.ats.crawl(self.c, self.ing, self.cfg)[:2], (5, 5))

    def test_only_recent_jobs(self):
        # 只要一周内发布的：列表上看得出老的不拉详情；详情里才有日期的拉了再判断；老的记下来，下一轮不再拉详情
        from datetime import datetime, timedelta, timezone
        ago = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cfg = self.ats.config({})
        self.assertEqual(cfg["max_age_days"], 7)
        self.assertTrue(self.ats.too_old({"posted_at": ago(10)}, cfg))
        self.assertFalse(self.ats.too_old({"posted_at": ago(3)}, cfg))
        self.assertFalse(self.ats.too_old({}, cfg))                                        # 没日期：判断不了，不算老
        self.assertFalse(self.ats.too_old({"posted_at": ago(11), "_age_days": 0}, cfg))   # Workday 重新挂出来：有一个日期新就算新
        self.assertTrue(self.ats.too_old({"_age_days": 31}, cfg))
        self.assertEqual([self.ats._workday_age(x) for x in ["Posted Today", "Posted Yesterday", "Posted 3 Days Ago", "Posted 30+ Days Ago", ""]],
                         [0, 1, 3, 31, None])
        self.board("bamboohr", "acme")
        job = lambda i, d: {"id": str(i), "title": "AI Engineer", "location": "Melbourne, VIC", "url": f"u{i}", "description": "x " * 50, "posted_at": d}
        listing = [job(1, ago(2)), job(2, ago(20)), job(3, None), job(4, None)]   # 3、4 的日期要拉详情才有
        detail_dates = {"3": ago(1), "4": ago(40)}
        calls = []
        def detail(j, b):
            calls.append(j["id"])
            if j["id"] in detail_dates:
                j["posted_at"] = detail_dates[j["id"]]
        with self.mock.patch.dict(self.ats.FETCH, {"bamboohr": lambda board: iter([dict(j) for j in listing])}), \
             self.mock.patch.dict(self.ats.DETAIL, {"bamboohr": detail}), self.mock.patch.object(self.ats.time, "sleep"):
            self.assertEqual(self.ats.crawl(self.c, self.ing, cfg)[:2], (2, 2))
            self.assertEqual(calls, ["1", "3", "4"])   # 2 在列表上就看得出老，不拉详情
            self.assertEqual(sorted(json.loads(self.c.execute("SELECT value FROM kv WHERE key='ats_old'").fetchone()[0])),
                             ["bamboohr:acme:2", "bamboohr:acme:4"])
            calls.clear()
            self.ats.crawl(self.c, self.ing, cfg)
            self.assertEqual(calls, [])   # 入过库的和记下的老职位都不再拉详情
            listing.pop(1)                 # 2 下架了：从记录里去掉
            self.ats.crawl(self.c, self.ing, cfg)
            self.assertEqual(json.loads(self.c.execute("SELECT value FROM kv WHERE key='ats_old'").fetchone()[0]), ["bamboohr:acme:4"])

    def test_crawl_keeps_boards_switched_off_meanwhile(self):
        # 拉的过程中用户在网页上关掉了一家：拉完不能把它又打开
        b = self.board()
        def fetch(board):
            self.c.execute("UPDATE ats_boards SET enabled=0 WHERE id=?", (b["id"],)); self.c.commit()
            return iter(self.jobs())
        with self.mock.patch.dict(self.ats.FETCH, {"ashby": fetch}):
            self.ats.crawl(self.c, self.ing, self.cfg)
        self.assertEqual(self.c.execute("SELECT enabled FROM ats_boards WHERE id=?", (b["id"],)).fetchone()[0], 0)

    def test_rate_limit_shared_across_boards(self):
        # 同一个招聘系统的限流是跨公司的：第一家被限流后，同一系统后面的公司这一轮不再拉详情；别的系统不受影响
        import urllib.error
        self.board("smartrecruiters", "acme"); self.board("smartrecruiters", "beta", "Beta"); self.board("bamboohr", "gamma", "Gamma")
        jobs = lambda board: iter([{"id": f"{board}{i}", "title": "AI Engineer", "location": "Melbourne, VIC", "url": f"u{board}{i}",
                                     "description": "x " * 50} for i in range(2)])
        calls = []
        def limited(j):
            calls.append(j["id"])
            raise urllib.error.HTTPError("u", 429, "Too Many Requests", None, None)
        with self.mock.patch.dict(self.ats.FETCH, {"smartrecruiters": jobs, "bamboohr": jobs}), \
             self.mock.patch.dict(self.ats.DETAIL, {"smartrecruiters": lambda j, b: limited(j), "bamboohr": lambda j, b: None}), \
             self.mock.patch.object(self.ats.time, "sleep"):
            seen, new = self.ats.crawl(self.c, self.ing, self.cfg)[:2]
        self.assertEqual(calls, ["acme0"])
        self.assertEqual((seen, new), (2, 2))   # bamboohr 的两条照常入库

    def test_crawl_ingest_and_dedupe(self):
        # SEEK 上已经有同一个职位：官网的帖子要挂到同一个 job 上，公司名用名单上的（和 SEEK 写法一致）
        self.ing.add(post()); self.c.commit()
        b = self.board()
        with self.mock.patch.dict(self.ats.FETCH, {"ashby": lambda board: iter(self.jobs())}):
            seen, new, failed, done, net = self.ats.crawl(self.c, self.ing, self.cfg)
            self.assertEqual((seen, new, failed, done, net), (1, 1, 0, 1, None))
            p = self.c.execute("SELECT * FROM postings WHERE source='ats'").fetchone()
            self.assertEqual(p["source_id"], "ashby:acme:1")
            self.assertEqual(p["company"], "Acme Pty Ltd")
            extra = json.loads(p["extra"])
            self.assertEqual((extra["quick_apply"], extra["apply_url"]), (False, "https://jobs.ashbyhq.com/acme/1/application"))
            seek_job = self.c.execute("SELECT job_id FROM postings WHERE source='seek'").fetchone()[0]
            self.assertEqual(p["job_id"], seek_job)
            self.assertEqual(self.c.execute("SELECT jobs, error FROM ats_boards WHERE id=?", (b["id"],)).fetchone()[:], (1, None))
            # 再抓一次：已见的不算新的
            self.assertEqual(self.ats.crawl(self.c, self.ing, self.cfg)[:2], (1, 0))

    def test_board_errors(self):
        import io, urllib.error
        gone, broken, fine = self.board(board="gone"), self.board(board="broken"), self.board(board="fine")
        def fetch(board):
            if board == "gone":
                raise urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO())
            if board == "broken":
                raise ValueError("bad json")
            return iter(self.jobs())
        with self.mock.patch.dict(self.ats.FETCH, {"ashby": fetch}):
            seen, new, failed, done, net = self.ats.crawl(self.c, self.ing, self.cfg)
        self.assertEqual((new, failed, done, net), (1, 2, 3, None))   # 单家出错不影响别家
        row = lambda b: self.c.execute("SELECT enabled, error FROM ats_boards WHERE id=?", (b["id"],)).fetchone()
        self.assertEqual(row(gone)["enabled"], 0)                    # 404：换了招聘系统，自动关掉
        self.assertEqual(row(broken)["enabled"], 1)
        self.assertIn("bad json", row(broken)["error"])

    def test_network_outage_resumes(self):
        """断网：出错的那家不记成出错、不标记已抓；run_ats 等网络恢复后从这家接着拉，不报错。"""
        first, second = self.board(board="first"), self.board(board="second")
        calls = []
        def fetch(board):
            calls.append(board)
            if board == "second" and calls.count("second") == 1:
                raise NetworkBlips.dns_fail(self)
            return iter([dict(j, id=f"{board}-{j['id']}") for j in self.jobs()])
        r = self.run
        with self.mock.patch.dict(self.ats.FETCH, {"ashby": fetch}), \
             self.mock.patch.object(r, "wait_for_network", return_value=True), \
             self.mock.patch.object(self.ats, "discover_from_postings", return_value=0), \
             self.mock.patch.object(self.ats, "probe_companies", return_value=(0, 0)), \
             self.mock.patch.object(self.ats.time, "sleep"):
            seen, new = r.run_ats(self.c, self.ing, {"ats": {"max_age_days": 0}})
        self.assertEqual(calls, ["first", "second", "second"])       # first 不重拉，second 断网后重拉
        self.assertEqual(new, 2)
        self.assertIsNone(self.c.execute("SELECT error FROM runs WHERE source='ats'").fetchone()[0])
        self.assertIsNone(self.c.execute("SELECT error FROM ats_boards WHERE id=?", (second["id"],)).fetchone()[0])

    def test_probe_not_recorded_when_unsure(self):
        """试代号时断网：不能把公司记成"没有招聘页"（每家只试一次，记错了就永远找不回来）。"""
        self.ing.add(post(company="Heidi Health")); self.c.commit()
        with self.mock.patch.object(self.ats, "try_board", return_value="unknown"):
            self.assertEqual(self.ats.probe_companies(self.c), (0, 0))
        self.assertEqual(self.c.execute("SELECT count(*) FROM ats_probes").fetchone()[0], 0)
        with self.mock.patch.object(self.ats, "try_board", side_effect=lambda a, s, c=None: (3, None) if (a, s) == ("ashby", "heidihealth") else None):
            self.assertEqual(self.ats.probe_companies(self.c), (1, 1))
        self.assertEqual(self.c.execute("SELECT found FROM ats_probes").fetchone()[0], "ashby:heidihealth")
        self.assertEqual(self.c.execute("SELECT origin, company FROM ats_boards").fetchone()[:], ("probe", "Heidi Health"))

    def test_discover_from_postings(self):
        self.ing.add(post(extra={"quick_apply": False, "apply_url": "https://jobs.lever.co/myob-2/1/apply"}, company="MYOB")); self.c.commit()
        self.assertEqual(self.ats.discover_from_postings(self.c), 1)
        self.assertEqual(self.ats.discover_from_postings(self.c), 0)   # 已经有了
        self.assertEqual(self.c.execute("SELECT ats, board, company, origin FROM ats_boards").fetchone()[:], ("lever", "myob-2", "MYOB", "apply_url"))

    def test_greenhouse_links_resolved_once(self):
        # grnh.se 短链接 / 公司域名带 gh_jid：发请求认出代号；认过的（认没认出来都算）不再请求；网络拿不准的下次再试
        urls = {"https://grnh.se/abc": "https://job-boards.greenhouse.io/roller/jobs/1?gh_src=abc",
                "https://boards.greenhouse.io/embed/job_app?token=222": "https://job-boards.greenhouse.io/embed/job_app?for=relex&token=222",
                "https://boards.greenhouse.io/embed/job_app?token=333": "https://boards.greenhouse.io/embed/job_app?token=333"}   # 认不出
        calls, down = [], {"on": True}
        def final(u):
            calls.append(u)
            if u.endswith("444") and down["on"]:
                raise OSError("network down")
            return urls.get(u, "https://job-boards.greenhouse.io/telix/jobs/444" if u.endswith("444") else u)
        links = ["https://grnh.se/abc", "https://www.relexsolutions.com/careers/?gh_jid=222", "https://jobs.elastic.co/x/333?gh_jid=333",
                 "https://telixpharma.com/careers/?gh_jid=444"]
        for i, u in enumerate(links):
            self.ing.add(other_post(i) | {"extra": {"quick_apply": False, "apply_url": u}, "company": f"Co{i}"}); self.c.commit()
        with self.mock.patch.object(self.ats, "_final_url", final):
            self.assertEqual(self.ats.discover_from_postings(self.c), 2)          # roller、relex；444 断网，333 认不出
            self.assertEqual(sorted(r[0] for r in self.c.execute("SELECT board FROM ats_boards")), ["relex", "roller"])
            calls.clear(); down["on"] = False
            self.assertEqual(self.ats.discover_from_postings(self.c), 1)          # 只再请求断网那条
            self.assertEqual(calls, ["https://boards.greenhouse.io/embed/job_app?token=444"])
            calls.clear()
            self.assertEqual(self.ats.discover_from_postings(self.c), 0)
            self.assertEqual(calls, [])

    def test_amazon_uses_each_jobs_company(self):
        # Amazon 一个站里好几个法人：入库用每个职位自己的公司名（已换成 LinkedIn 的写法），不用名单上的
        self.board("amazon", "AUS", "Amazon")
        jobs = [{"id": "1", "title": "Forward Deployed Engineer", "location": "Melbourne, Victoria, AUS", "country": "AUS", "url": "u1",
                 "description": "x " * 50, "company": "Amazon Web Services (AWS)"}]
        with self.mock.patch.dict(self.ats.FETCH, {"amazon": lambda b: iter(jobs)}):
            self.ats.crawl(self.c, self.ing, self.cfg)
        self.assertEqual(self.c.execute("SELECT company FROM postings WHERE source='ats'").fetchone()[0], "Amazon Web Services (AWS)")
        self.assertEqual(self.ats.utc("December  3, 2026"), "2026-12-03T00:00:00Z")   # Amazon 的日期写法

    def test_probe_name_check(self):
        """接口给了公司名的，要和我们的对得上，防止同一个代号是别家公司。"""
        with self.mock.patch.dict(self.ats.FETCH, {"greenhouse": lambda s: iter([{"id": 1, "title": "x", "company": "Shield AI"}])}):
            self.assertIsNone(self.ats.try_board("greenhouse", "shield", "Shield"))
            self.assertIsNotNone(self.ats.try_board("greenhouse", "shield", "Shield AI Pty Ltd"))
        # 接口不给公司名的（Ashby、BambooHR；Breezy 回的是代号）：至少要有一个澳洲职位才算（2026-12-11：bamboohr「seek」是犹他州的另一家）
        us = [{"id": 1, "title": "x", "location": "Seattle, WA"}, {"id": 2, "title": "y", "location": "Remote", "country": "US"}]
        with self.mock.patch.dict(self.ats.FETCH, {"ashby": lambda s: iter(us), "breezy": lambda s: iter([{"id": 1, "title": "x", "company": "iterate", "location": "Dublin, IE"}])}):
            self.assertIsNone(self.ats.try_board("ashby", "propel", "Propel"))
            self.assertIsNone(self.ats.try_board("breezy", "iterate", "Iterate"))
            self.assertIsNotNone(self.ats.try_board("ashby", "propel", None, check_name=False))   # 手动贴的链接不查
        with self.mock.patch.dict(self.ats.FETCH, {"ashby": lambda s: iter(us + [{"id": 3, "title": "z", "location": "Melbourne, Victoria"}])}):
            self.assertIsNotNone(self.ats.try_board("ashby", "neara", "Neara"))
        # 别的系统回的公司名就算和代号一样也是真名字（SmartRecruiters「SEEK」），照常只核对公司名
        with self.mock.patch.dict(self.ats.FETCH, {"smartrecruiters": lambda s: iter([{"id": 1, "title": "x", "company": "Synechron", "location": "Geneva"}])}):
            self.assertIsNotNone(self.ats.try_board("smartrecruiters", "synechron", "Synechron"))
