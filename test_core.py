"""核心测试（进 git，不依赖个人配置：有本机 filters.toml 时会读它，没有时退回 filters.example.toml）。

  python3 -m unittest test_core

覆盖 ARCHITECTURE.md 联动清单里要求的"预期结果"。每个测试都要在对应的 bug 回来时失败（写测试时逐个验证过）。
"""
import os, shutil, sqlite3, tempfile, threading, time, unittest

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
