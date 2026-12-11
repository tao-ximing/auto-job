# 修改记录（CHANGELOG）

新的在最上面。每次提交都要加一条，**标题必须和提交标题完全一致**（`docs_check.py` 按标题核对）。
项目现在是什么样看 [ARCHITECTURE.md](ARCHITECTURE.md)；这里记的是每次改了什么、为什么、数据动了什么、怎么验证的。

每条的格式：
```
## <提交标题>
<日期> · <提交号，写的时候还没有就留空，下次补>
- 起因：用户遇到的问题 / 提的需求 / 审查发现
- 改了什么：行为上的变化
- 文件：
- 数据：迁移、补数据、手动改的记录、备份在哪（没有就写"无"）
- 验证：实际做了什么验证（没做的不写）
- 遗留：还没解决的、有意不做的
```

---

## Stop reading "if you're not selected" in an application acknowledgement as a rejection
2026-12-11 · 
- 起因：用户看到最新一条「被拒」其实是 Neara 的投递确认信（「Thank you … for applying to Neara!」），问为什么判成拒信。查下来是规则判的，不是 Gemini：信里有一句「If you're not selected for an interview, keep an eye on our careers page」，命中了拒信措辞 `not selected for`，规则当成「可信」，Gemini 只补了公司名（所以 `classified_by` 记的是 gemini）。用新规则把库里 213 封存了正文的邮件过了一遍，还有一封一样的：2026-12-03 Grafana Labs 的确认信（「If you are not selected for this position…」）。
- 改了什么：拒信措辞前面、同一句里紧挨着条件词（if / should / unless / in the event / in case / whether）的不算拒绝（`gmail_sync.is_rejection`、`REJECT_COND`）。
- 文件：`gmail_sync.py`、`test_core.py`（新增 `EmailRejectRules` 2 个）、`ARCHITECTURE.md`（5.2 规则模板、第 2 节 test_core 说明）、`CHANGELOG.md`（补上一条的提交号）。
- 数据：
  - 先备份 `jobs.db-before-reject-fix-20261211`（项目目录，不进 git）。
  - 两封邮件 `status` 改成 applied：`1a26324a970e3c4d`（Neara）、`1a2390c4e7d259d1`（Grafana Labs）。
  - 职位 1935（Neara AI Product Engineer）状态 rejected → applied，时间线加一条「更正」。职位 1090（Grafana Labs）12-09 收到了真拒信，状态仍是被拒，时间线加一条说明。
  - 另外（和这次的代码无关，用户要求的批量操作）：用户看过待处理后，让把待处理的 120 个职位全部改成 skipped（不投），每个加一条时间线「批量：待处理全部移到不投」。改前备份 `jobs.db-before-bulk-skip-20261211`。
- 验证：
  - 库里 213 封存了正文的邮件：旧规则命中拒信措辞 28 封，新规则 26 封，少掉的正好是这两封确认信，其余真拒信照样命中。
  - `python3 -m unittest test_core`（43 个）、`python3 -m unittest test_rules`、`python3 docs_check.py` 通过；把 `is_rejection` 换回直接 `REJECT.search`，`EmailRejectRules` 失败。
- 遗留：只认得这几个条件词；「Unfortunately, if…」这种条件句里夹着真拒绝的写法会漏判（目前库里没有）。

## Only take career-site jobs posted in the last week, and show one company-site apply button per job
2026-12-11 · ea3d5e6
- 起因：
  - 用户让统计这一轮待处理的 123 个职位：及格（≥60）只有 8 个，110 个低于 45；115 个只来自官网，其中 88 个发布超过一周，都是第一次抓一家公司时带进来的积压职位（12-11 入库的 103 条官网帖子里 92 条超过一周）。按公司名试代号还剩 364 家没试，按每轮 40 家还会持续进来两天左右。用户选只抓一周内发布的。
  - 用户问为什么每轮只试 40 家：当时定得保守；实测一家约 1.3 秒，40 家约 1 分钟。
  - 用户截图问 City of Casey 的职位为什么还是两个「去官网投递」（见下）。
- 改了什么：
  - 官网职位只要发布 7 天以内的（`searches.toml` 的 `[ats] max_age_days` 可改，0 = 不限）。日期只要有一个在期限内就算新（Workday 重新挂出来的职位，列表上是「Posted Today」，详情的 startDate 是 11 天前）；没有日期的照收。列表上看得出老的不拉详情；老职位的 id 记下来，以后不再拉详情。已经入库的老职位不动。
  - 按公司名试代号每轮 40 家 → 150 家（约 3 分钟）。
  - 投递按钮：上一条提交的「去掉 `?` 后相同才合」合不了 City of Casey：SEEK 和 LinkedIn 给的是同一个 PageUp 职位（497021）的两种地址（`/apply/896/aw/applicationForm/...?lJobID=497021` 和 `/apply/896/gateway/Default.aspx?...sJobIDs=497021`）。库里还有公司自己域名 + 招聘系统域名、中介跳转 + 招聘系统、`grnh.se` + `greenhouse.io`、`account.amazon.jobs` + `www.amazon.jobs` 这类。现在去官网的链接（不在 SEEK / LinkedIn）一个职位只给一个按钮，有官网抓到的（`source=ats`）用它的地址，没有就用排在前面的；去 SEEK / LinkedIn 的照旧按域名 + 路径比，邮件不合。
- 文件：`ats.py`（`DEFAULTS` 的 `max_age_days`、`too_old`、`_workday_age`、`fetch_workday` 的 `_age_days`、`crawl_board` 的 `old` / `old_now`、`crawl` 读写 `kv.ats_old`、`PROBE_PER_RUN`）、`test_core.py`（新增 `test_only_recent_jobs`；原有官网测试的假职位日期是写死的，关掉年龄限制）、`searches.example.toml`、`static/index.html`（`applyKey`、`applyGroups`）、`checks/ui_check.mjs`（第 3 项：合成的按钮只查它去官网；一个职位去官网的按钮多于一个就报错）、`ARCHITECTURE.md`（1.2、5.6、5.7、`kv` 键 `ats_old`）、`CHANGELOG.md`（补上一条的提交号）。
- 数据：无（老职位不动；`kv.ats_old` 下一轮抓取时建）。
- 验证：
  - `python3 -m unittest test_core`（41 个）、`python3 -m unittest test_rules`、`python3 docs_check.py`、`node checks/ui_check.mjs`（iPhone 和电脑）都通过。
  - 改坏一处（不看记下的老职位），`test_only_recent_jobs` 失败。
  - 真实接口（2026-12-11，`crawl_board` 不写库）：Neara（Ashby）12 个职位留 3 个、跳过老的 9 个；BJAK（Ashby）46 个都是一周内的；REA（Workday）在列表上就跳过 2 个老的、没拉详情。试代号 5 家各用 1.1–1.6 秒。
  - 投递按钮：在页面里用 `applyGroups` 过了 `/api/jobs?view=all` 的 1000 个职位（324 个多来源），没有一个职位有两个去官网的按钮；City of Casey 那个确认只有一个（PageUp 地址）。
- 遗留：
  - 2026-12-11 之前第一次抓带进来的老职位还在待处理里，要手动处理。
  - 没有日期的官网职位照收；有的公司长期挂同一个职位、日期不刷新，一周后就再也抓不到（已经入库的不受影响）。
  - 两个官网地址里有一个是中介跳转、又没有官网抓到的帖子时，用的是排在前面那个。

## Treat well-known companies as referral-first, and show one apply button when several sources lead to the same page
2026-12-11 · bb96e56
- 起因：用户说大厂不找人内推基本不理（多年的经验：只有刚毕业投 graduate 岗和找人内推的时候有回音，德勤都不回）。大厂指澳洲叫得上名字的公司（Amazon、Google、四大、Kmart、Officeworks、Chemist Warehouse……），不是按招聘系统分；三样都要：标出大厂、内推联系记录、校友 / 前同事搜索链接。
- 改了什么：
  - 大厂名单：代码里约 100 家（`referral.BIG_SEED`，每家几种写法），按公司名去掉后缀后**完整相等**匹配，相近的小公司不会算进来。网页上详情「⋯」可以「标为大厂 / 不算大厂」，「我的」页列出自己加的和去掉的、可撤销。
  - 大厂职位：卡片上「先找内推」（待处理、还没人帮推时）；详情里找人区块改名「大厂：先找内推」并**放到投递按钮前面**。不是大厂的照旧在后面。
  - 内推联系记录：详情里「+ 记一个联系的人」（名字、LinkedIn 链接、联系日期、状态：已联系 / 回复了 / 已帮我推 / 不帮忙、备注），按公司记，同一家公司的职位共用。已联系 5 天还没回的标「该跟进了」，卡片上显示「内推该跟进」「有人帮推」「已联系 N 人」。
  - 校友 / 前同事：「我的」页多了「找内推」分组（学校、以前的公司，逗号分隔），每一项在详情里多一个 LinkedIn 人员搜索链接。还是只生成链接，程序不去 LinkedIn 搜人。
  - 投递按钮去重：用户看截图问 REA 的职位为什么有两个投递链接。加了官网来源后，LinkedIn 帖子的官网链接（多带 `?source=LinkedIn`）和官网抓到的是同一页，详情里每条帖子一个按钮就成了两个一样的。现在地址去掉 `?` 后面的部分相同的只给一个按钮（`applyKey`、`applyGroups`），留排在前面那条的。库里 542 个多来源职位里 195 个原来有这种重复按钮（2026-12-11 按同样的规则统计）。
- 文件：`referral.py`（新）、`db.py`（表 `referrals`）、`web.py`（`list_jobs` 的 `big` / `ref`、`job_detail` 的 `job.big` / `referrals`、`GET/POST /api/bigco`、`POST /api/referrals`、`POST /api/referrals/<id>/delete`）、`static/index.html`（`applyKey`、`applyGroups`、投递按钮的 `data-pi`；`referralHtml` 加大厂标题、联系人、校友 / 前同事链接，`refSheet`、`refProfile`、`REF_STATUS`、卡片标签、`moreSheet` 的大厂开关、「我的」页的「找内推」默认项和「大厂（先找内推）」、启动时读个人资料）、`test_core.py`（新增 `Referrals` 4 个）、`checks/ui_check.mjs`（第 3 项投递按钮按 `data-pi` 找，合成一个的只比去掉 `?` 后的地址，并检查没有两个按钮投到同一页；第 5 项加大厂样本、检查找人区块在投递按钮前 / 后、链接数按个人资料算，普通样本只挑非大厂）、`ARCHITECTURE.md`（第 2 节、`kv` 的 `profile` / `big_companies`、新表 `referrals`、5.6、新 5.8、第 6、8、9、10、11 节）、`README.md`、`README.zh-CN.md`、`CHANGELOG.md`（顶部表格加一行；补上一条的提交号）。
- 数据：改表前备份 `jobs.db-before-referrals-20261211`（项目目录，不进 git）。新表由 `db.connect()` 建，老数据不动。点页面测试时加的联系人、标的大厂（Bosch）都已删掉，`kv.big_companies` 已清空（2026-12-11 确认 `referrals` 0 行）。
- 验证：
  - `python3 -m unittest test_core`（40 个）、`python3 -m unittest test_rules`、`python3 docs_check.py`、`node checks/ui_check.mjs`（iPhone 和电脑，含大厂样本 REA Group #794）都通过。
  - 库里的公司名过一遍：Kmart Australia Limited、CommBank / Commonwealth Bank、PwC Australia、Westpac Group、Coles Group、Amazon Web Services (AWS)、Australia and New Zealand Banking Group Limited 等认成大厂；Bendigo Kangan Institute、Lawson Delaney、Renaissance InfoSystems、CyberCX, Part of Accenture 不算。
  - Playwright 在 iPhone 尺寸点了一遍：记一个联系人（12/1 联系的显示「10 天没回，该跟进了」，列表 `ref` 是 `{n:1, due:1}`）、改成「已帮我推」、删除；给 Bosch 标为大厂后详情标题变「大厂：先找内推」，在「我的」页去掉。这一步发现两个问题并修了、补了测试：去掉自己加的公司会被记成「不算大厂」（显示小写代号）；恢复初始名单里的公司会被记成「自己加的」。
- 遗留：
  - 名单是手写的，漏的靠网页上标；公司名写法差太多（只写子品牌等）对不上。
  - 联系人按公司名对，同一家公司不同写法（`company_key` 不同）看不到彼此的记录。
  - 标「已帮我推」不自动改职位状态，投了要自己点「已投」。

## Recognise Greenhouse short and company-domain links, and add Rippling and Amazon to the career sites
2026-12-11 · 5d1b9c2
- 起因：用户问认不出的招聘系统能不能像 LinkedIn 那样用浏览器点。按投递系统统计了库里 1070 条带官网链接的帖子，没有公开接口的那几种系统很少（见顶部表格），用户同意不开浏览器；统计里发现 Greenhouse 的短链接和挂在公司自己域名下的链接（约 20 家）没认出来，另有 Rippling（5 家）和 Amazon 有公开接口。
- 改了什么：
  - Greenhouse 短链接（`grnh.se`）跟跳转认出代号；公司自己域名下带 `gh_jid` 的，请求 Greenhouse 的嵌入页 `embed/job_app?token=<职位 id>`，它会跳到带 `for=<代号>` 的地址。每条链接只请求一次（记在 `kv.ats_gh_tried`），网络拿不准的下次再试。
  - 新系统 Rippling：列表 + 详情（JD、公司名、发布时间），也加进按公司名试代号。
  - Amazon（amazon.jobs）：按国家拉澳洲，列表里就有完整 JD。法人名换成 LinkedIn 的写法（带 Web Services 的是「Amazon Web Services (AWS)」，其余「Amazon」），每个职位用自己的公司名。
  - `ats.utc` 认 Amazon 的日期写法（「December  3, 2026」）。
- 文件：`ats.py`（`LABEL`、`PROBE_ATS`、`utc`、`parse_url`、`gh_jid`、`needs_resolve`、`_final_url`、`resolve_greenhouse`、`fetch_rippling`、`detail_rippling`、`fetch_amazon`、`JOB_COMPANY`、`board_url`、`crawl_board`、`discover_from_postings`）、`test_core.py`（`OfficialSites` 加 2 个、`test_parse_url` 加 5 种链接）、`ARCHITECTURE.md`（第 2 节、`kv` 键 `ats_gh_tried`、`ats_boards` 的 `ats` / `board`、5.7 表格和名单说明、第 7、8、11 节）、`README.md`、`README.zh-CN.md`、`CHANGELOG.md`（顶部表格加一行；补上一条的提交号）。
- 数据：
  - 名单新加 22 家（2026-12-11）：Greenhouse 16（短链接 / 自有域名认出来的，Afterpay / Cash App 的短链接都跳到 Block 的招聘页）、Rippling 5、Amazon 1。`kv.ats_gh_tried` 记了 28 条。
  - 手动改：`greenhouse:block` 的公司名改成 Afterpay（原来是第一条帖子上的 Cash App；LinkedIn 上 4 条里 3 条写 Afterpay）；`amazon:AUS` 的公司名改成 Amazon（只在名单上显示，入库用每个职位自己的）。
  - 抓取后（`runs` 1433）：Amazon 65 条（24 条和 LinkedIn 已有的合并）、新认出的 Greenhouse 公司 23 条（15 条合并）、Rippling 10 条（6 条合并）。Cribl 的 Greenhouse 页 404，自动关掉。
- 验证：
  - `python3 -m unittest test_core`、`python3 -m unittest test_rules`、`python3 docs_check.py`、`node checks/ui_check.mjs` 都通过（test_core 36 个）。
  - 改坏 2 处，各自的测试都失败：断网时把链接记成认过、Amazon 用名单上的公司名。
  - 真实接口：`resolve_greenhouse` 认出 ROLLER、Block、RELEX，Elastic 认不出（嵌入页直接 404，不跳）；`python3 ats.py fetch rippling amber / infoxchange`、`fetch amazon AUS`（65 条，Amazon 52、AWS 13）。
  - 整轮 `python3 run.py --only ats`（不推送）：151 家，出错 1 家（Cribl），看到 495 条、新增 103 条，用时 10.0 分钟（新加的 22 家第一次拉）。
- 遗留：
  - 一个招聘页挂好几个品牌的（Block）只能填一个公司名，Square / Cash App 的职位和 LinkedIn 上的对不上。
  - Elastic 这种嵌入页不跳的认不出，靠按公司名试代号。
  - Amazon 职位名带 Engineer 的数据中心技术员也会进来，靠过滤和打分排后。

## Pull jobs straight from company career sites: 11 applicant tracking systems, deduplicated with SEEK and LinkedIn
2026-12-11 · d74d321
- 起因：用户想找 SEEK / LinkedIn 上没发出来的职位，要求把公司官网的招聘系统也加进来一起去重（「还有啥别的招聘系统么，要加就都加上呗」）；又问公司名单怎么来，选了自动建名单 + 网页上手动加。
- 改了什么：
  - 新来源 `ats`（网页上叫「官网」）：调 11 种招聘系统的公开职位接口（Greenhouse、Lever、Ashby、SmartRecruiters、Workable、Breezy、BambooHR、Teamtailor、Workday、Oracle HCM、PageUp），不登录、不开浏览器。按职位名（工程 / AI 类）和地点（墨尔本、澳洲远程、只写 Australia 的）筛，新职位拉 JD 后和 SEEK / LinkedIn 一起入库、去重、打分、推送。整轮抓取里约 3 小时跑一次（`--ats-min-interval`，默认 170 分钟），定时器不用改。
  - 公司名单：每轮从 SEEK / LinkedIn 帖子的官网投递链接里认出招聘系统和代号；每轮再拿库里 40 家公司名去 7 个系统试代号（有职位、接口给的公司名完全相等才算；接口不给公司名的要至少有一个澳洲职位）；搜索引擎找到的用 `ats.py add` 加；网页菜单「官网公司名单」能看名单、开关、贴链接或公司名加。
  - 出错处理：单家出错只记在名单上，全部出错或网络一直不通才标红；招聘页 404 自动关掉这家；中途断网停在那家、恢复后接着拉；试代号时网络拿不准不记成"没有"；429 等 5 秒、20 秒重试，还被限流就同一招聘系统剩下的新职位（这家和后面的公司）这一轮都不拉详情，下一轮再拉（Workday 限流按 IP、跨公司）。
  - Workday 列表先按澳洲筛：有「Australia」国家项用国家项，只有城市级地点项（Palo Alto Networks）选所有澳洲地点。之前没筛的会给全世界一千多个职位逐个拉详情。
  - 投递按钮：官网职位是「去官网投递」，iPhone 上走 Chrome（`quick_apply` 总是 false）。
- 文件：`ats.py`（新）、`db.py`（表 `ats_boards`、`ats_probes`）、`run.py`（`ATS_MIN_INTERVAL`、`ats_due`、`run_ats`、`HOSTS["ats"]`、`--only ats`、`--ats-min-interval`）、`web.py`（`GET /api/ats`、`POST /api/ats/add`、`POST /api/ats/toggle`）、`static/index.html`（`SRC` 加「官网」、来源下拉框、菜单「官网公司名单」`atsSheet`、开关和添加）、`checks/ui_check.mjs`（官网职位的投递链接、第 7 项官网公司名单：等页面启动完、弹层滑到位再点）、`test_core.py`（新增 `OfficialSites` 11 个）、`searches.example.toml`（可选 `[ats]` 段的说明）、`ARCHITECTURE.md`（总览、1.2、第 2 节、3.1、第 4 节两张新表和 `postings` / `search_hits` / `runs` / 4.1、5.6、新 5.7、第 6–11 节）、`README.md`、`README.zh-CN.md`、`CHANGELOG.md`（顶部表格加 4 行；补上 6 条旧记录的提交号）。
- 数据：
  - 改表前备份 `jobs.db-before-ats-20261211`（项目目录，不进 git）。两张新表由 `db.connect()` 建，老数据不动。
  - 名单（2026-12-11）：从官网链接认出 111 家（Workday 39、Ashby 22、Greenhouse 18、SmartRecruiters 8、PageUp 7、Oracle 6、Lever 4、BambooHR 2、Teamtailor 2、Workable 2、Breezy 1）；试代号到这时试了 74 家、加了 7 家；搜索引擎找到、手动加 2 家（Axon、BJAK；另有 Grafana Labs、Kraken、Mable 已在名单上，Lyrebird Health、Amber Electric 的 Lever 页当时没有职位，没加）。
  - 手动改：BJAK 的公司名（Ashby 不给公司名，原来是代号 `bjakcareer`）；前两次试跑是改代码后手动停的，`runs` 1421、1423 补了 `finished_at` 和 error「手动停止（改代码后重跑）」。
  - 试代号试中的 20 家用最终规则复查（`try_board`）：关掉 5 家同名的别家公司（Breezy `iterate` 都柏林、Ashby `andromeda` / `propel` / `hatch` 和 BambooHR `andromeda` 美国），error 写「复查：…」；BambooHR `seek`（犹他州的 Seek，有一个墨尔本职位，规则挡不住）手动关掉。这些公司没有职位入库过（按 `extra` 的 ats / board 查过）。
  - 前两次试跑是旧代码、中途停的：第一次入库官网帖子 90 条（Workday 没按澳洲筛、拉详情一直 429 时停的），第二次入库 17 条（CommBank 拉详情一直 429 时停的）。
- 验证：
  - `python3 -m unittest test_core`（34 个通过）、`python3 -m unittest test_rules`（通过）、`python3 docs_check.py`（通过）、`node checks/ui_check.mjs` 对正式服务通过（iPhone 和电脑，含官网职位的投递链接和官网公司名单），连跑 5 次都过。第 7 项起初偶发超时：菜单弹层还在滑入时按钮在屏幕外，Playwright 点之前先把它滚进来，这一滚触发了「下滑关闭」；改成等按钮位置稳定再点（真人点不会这样，页面不用改）。
  - 逐个改坏 8 处，各自的测试都失败：断网时把这家记成拉过、试代号拿不准时记成没有、公司名前缀匹配、`want_location` 不看职位名括号、拉详情被限流后继续拉、限流不跨公司共享、拉完把网页上关掉的公司又打开、不给公司名时不要求澳洲职位。
  - 11 种系统都用真实公司试过接口（REA Workday、Airwallex Ashby、MYOB Lever、Oracle `ebuu`、PageUp 772 等），以及不存在的代号各回什么（多数 404，SmartRecruiters 200 空，BambooHR 跳回官网首页）。
  - 真实抓取 `python3 run.py --only ats`（不推送，2026-12-11 第三次试跑，`runs` 1424）：拉了 123 家，出错 1 家（Corrs Chambers Westgarth 的 PageUp 页 404，自动关掉），看到 366 条、新增 259 条，用时 18.4 分钟（第一次，几乎每条都要拉详情）。库里官网帖子共 366 条（含前两次的 107 条），203 条挂到了 SEEK / LinkedIn 已有的职位上；只在官网上、没被过滤的职位 81 个。Workday 拉详情普遍被限流（Palo Alto、NVIDIA、Aurecon 等），按设计留到下一轮。打分 68 个，失败 0。紧接着第四次（`runs` 1428，还是限流不跨公司共享之前的代码）：看到 392 条、新增 26 条，用时 14.4 分钟，其中约十家 Workday 每家先白等 25 秒——这就是改成跨公司共享限流的原因；改了之后的整轮用时没再实测。整轮抓取平时 5–16 分钟（`journalctl` 2026-12-10/11），加上官网仍在 `TimeoutStartSec=45min` 之内，待下一次定时任务确认。
- 遗留：
  - Workday、Oracle、PageUp 只能从链接加；Ashby、Breezy 不给公司名，试代号可能试中同名的别家公司（地点筛选挡住海外职位，发现了在网页上关掉）。
  - 职位下架不会标记（和 SEEK / LinkedIn 一样）。
  - 试过一次没试中的公司以后不再试。

## Open emails in the Gmail app on iPhone: copy a search for the message, then open the app
2026-12-11 · cd80b95
- 起因：用户要求点「打开邮件」直接打开 iPhone 上 Gmail App 里的那封邮件。之前是网页版链接（`https://mail.google.com/...`，新标签页），在主屏幕 PWA 里开在内嵌浏览器。
- 改了什么：
  - 查下来 iPhone 上没有能直接打开某一封邮件的链接（见顶部表格），用户选了「复制搜索词 + 打开 App」。
  - iPhone 上点「打开邮件」（详情的相关邮件、未归类邮件弹层）和按邮件建的职位的「在 Gmail 打开」：把 `from:<发件人> "<标题>"` 复制到剪贴板，提示「已复制搜索词，到 Gmail 搜索框里粘贴」，再跳 `googlegmail://`。按邮件建的职位找不到对应邮件时还是 `googlechromes://` 网页版。
  - 电脑上不变：网页版那一封，新标签页。
- 文件：`static/index.html`（`mailSearch`、`mailLink`、新的 click 监听、相关邮件 / 未归类邮件 / 投递按钮三处）、`checks/ui_check.mjs`（按邮件建的职位在 iPhone 上的预期改成 `googlegmail://` + 搜索词；新增第 6 项「打开邮件」：电脑上的地址，iPhone 上点击后剪贴板内容）、`ARCHITECTURE.md`（5.6 表格 `source=email` 行、第 9 节网页 / iPhone、第 2 节和第 8、10 节的 ui_check 说明）、`CHANGELOG.md`（顶部表格加两行：`googlegmail:///cv=`、抓 HiringCafe）。
- 数据：无。
- 验证：
  - `node checks/ui_check.mjs` 对正式服务通过（iPhone 13 和电脑两种尺寸，含新的「打开邮件」和按邮件建的职位）。
  - 把相关邮件的链接临时改回网页版，ui_check 报「地址应该是 googlegmail://」，改回后通过。
  - 没在真 iPhone 上试：`googlegmail://` 能不能从主屏幕 PWA 拉起 Gmail App、剪贴板写入在 iOS 上是否成功，都还要用户实际点一下确认。
- 遗留：只能停在收件箱，要自己在搜索框粘贴；标题被改过（比如 Re:）的会话靠发件人 + 标题可能搜不到，搜不到时把引号里的部分删掉再搜。

## Ride out short network outages: wait and retry instead of reporting every source as failed
2026-12-05 · 06d211e
- 起因：2026-12-05 19:01 前后断网两三分钟。每分钟的邮件检查直接崩溃（退出码 1，触发 OnFailure 推送「抓取崩溃」）；19:04 的整轮抓取 SEEK、LinkedIn、Gmail 全部报 `Temporary failure in name resolution`，LinkedIn 还被当成登录失效、提示重新登录。网页顶部红条一直挂到下一轮。2026-12-03 18:00 SEEK 也有一次读超时。
- 改了什么：
  - 每个来源开始前先连一下它的主机，连不上每 15 秒试一次，最多等 10 分钟；一轮里等满过一次后，后面的来源不再等。10 分钟还不通才记一条「网络不通：等了 10 分钟还连不上 <主机>，这一轮跳过」，不再是一大段 traceback。
  - 进行中遇到网络错误（DNS 失败、连不上、超时；服务器回的 4xx / 5xx 不算）：SEEK 把出错的那条搜索重来一次，Gmail 把同步重来一次。
  - LinkedIn 登录模式退出码 3 时先看网络：不通就等恢复后重跑一次，一直不通报「网络不通」，不再提示重新登录、不去跑不登录模式。网络通的时候照旧当登录失效。
  - 每分钟的邮件检查遇到网络错误打一行日志后正常退出，不触发崩溃推送，下一分钟再试。
- 文件：`run.py`（`NET_WAIT`、`NET_STEP`、`HOSTS`、`is_network_error`、`net_ok`、`wait_for_network`、`net_down_error`、`run_seek`、`run_linkedin`、`run_gmail`、`gmail_poll`）、`test_core.py`（新增 `NetworkBlips`）、`ARCHITECTURE.md`（1.2、1.3、第 2 节、第 7 节 LinkedIn 登录模式、第 12 节「抓取」）。
- 数据：无。`runs.seen`（SEEK）改为按帖子 id 去重计数，重试时不重复算。
- 验证：
  - `python3 -m unittest test_core`（23 个通过，新增 7 个）、`python3 -m unittest test_rules`（通过）、`python3 docs_check.py`（通过）。
  - 逐个改坏 9 处（SEEK 不重试、LinkedIn 不重跑、断网当登录失效、邮件检查断网照样崩溃、放弃过还继续等、Gmail 不重试、超时不算网络错误、不看异常链、重试重复计数）：每一处 `NetworkBlips` 都失败。
  - 真断网（`unshare -rn`，没有网络的进程）：`wait_for_network` 每 15 秒试一次，到时间返回 False，之后不再等；`run.py --gmail-poll` 打一行「网络不通」，退出码 0。
  - 正常网络下 `python3 run.py --only seek`：看到 48 条，`runs` 没有错误。
  - 没有在真断网时跑完整的一轮（LinkedIn 的重跑路径只用假的 `linkedin.mjs` 进程测过）。
- 遗留：
  - 断网超过 10 分钟，这一轮还是会报错（只是变成一句「网络不通」）。
  - `resolve_seek_links`、`email_lookup` 里的网络错误没有单独重试（前者只打日志；后者在 Gmail 同步之后，出错会记进 gmail 的 `runs.error`）。
  - 已经显示的红条要等下一轮整点抓取成功后才消失。

## Find people to ask for a referral: LinkedIn people-search links in the job detail
2026-12-04 · 1e1cfa3
- 起因：用户说海投没用，要加公司里的人求内推，希望在职位里直接给出 LinkedIn 上可以加的人。
- 改了什么：详情里投递按钮下面加「找人内推」，三个 LinkedIn 人员搜索链接：二度人脉、工程师、招聘 / HR，都限定这家公司（关键词）和澳大利亚。程序本身不访问 LinkedIn，点开后在 LinkedIn 里自己挑人加。公司名去掉 Pty Ltd、Australia、Group 等后缀再搜（「Accenture Australia」→「Accenture」）。所有来源都是中介帖时提示搜到的是中介的人。卡片里的按钮换了底色。
- 文件：`static/index.html`（`AU_GEO`、`companyName`、`peopleSearch`、`referralHtml`、`renderDetail`、`.sec .link-btn` 样式）、`checks/ui_check.mjs`（新增「找人内推」检查）、`ARCHITECTURE.md`（第 2 节、第 8 节「网页」、第 9 节「网页 / iPhone」、第 10 节）、`CHANGELOG.md`（放弃方案表加一行）。
- 数据：无。只改了静态页面，不用重启服务。
- 验证：
  - `node checks/ui_check.mjs` 对正式服务跑，iPhone 13 和桌面 Chrome 都通过：公司名清理 10 种写法（含「Commonwealth Bank of Australia」不变、只有「Australia」时保留原名）；普通职位 #1169（Accenture Australia → Accenture）三个链接的路径、关键词、`geoUrn`、只有第一个带 `network`、电脑上新标签页打开；中介帖 #1204 有提示，普通职位没有。
  - iPhone 尺寸截图看过版面。
  - 提交前（2026-12-05）单独用这次提交里的 `ui_check.mjs` 对正式服务再跑一遍：全部通过。
  - 澳大利亚的 geoUrn 101452733 来自网上的第三方资料（Captain Data 帮助文档、GitHub gist），没有登录 LinkedIn 实际点开验证。
- 遗留：
  - 没有在真的 LinkedIn 账号里点开过这些链接，搜索结果好不好、iPhone 上会不会进 LinkedIn App 都待确认。
  - 只按关键词匹配公司名，没用 LinkedIn 的公司 id（`currentCompany`）：库里没有公司 id，要拿就得去 LinkedIn 抓。名字很普通的公司（如 Salt）会搜到不相干的人。

## Copy a job's JD with one tap from the detail panel
2026-12-04 · f3bb065
- 起因：用户要求给 JD 加一键复制。
- 改了什么：详情「职位描述」标题旁加「复制」，复制第一个来源的完整 JD；同一职位有其他来源时，每个来源的 JD 折叠标题里也有「复制」，点了不会展开 / 收起。复制的是接口返回的原文，不受页面折叠影响；没有 JD 的不显示按钮。复制成功弹「已复制 JD」。
- 文件：`static/index.html`（`renderDetail`、点击处理 `jd-copy`）、`checks/ui_check.mjs`（新增「复制 JD」检查）、`ARCHITECTURE.md`（第 2 节 ui_check 说明、第 8 节「网页」、第 9 节「网页 / iPhone」、第 10 节）。
- 数据：无。只改了静态页面，不用重启服务；已打开的页面会因为 `ver` 变化自动重新加载。
- 验证：`node checks/ui_check.mjs` 对正式服务跑：iPhone 13 和桌面 Chrome 两种尺寸下「复制 JD」都通过（#418，有两个来源：第一个来源和第二个来源复制出来的都和接口返回的原文完全一致，点第二个来源的按钮后 `<details>` 没展开）。改之前同一检查失败（找不到按钮）。提交前（2026-12-05）单独用这次提交里的 `ui_check.mjs` 对正式服务再跑一遍：全部通过。
- 遗留：无。

## New jobs stay hidden until they are scored, for at most 90 minutes
2026-12-01 · 2961a95
- 起因：用户在「待处理」里看到「待打分」的职位，要求没打分的先不要显示。查日志：截图里的 #932 入库 17 秒后就打上分，截图正好在这中间；但 #919 打分超时（240 秒），等下一轮补打，约 63 分钟里一直显示「待打分」。
- 改了什么：
  - 「待处理」的列表和数字不再包含还在等打分的新职位（状态 new、没分、没手动放行、入库不到 90 分钟）。满 90 分钟还没分的照样显示（带「待打分」），agy 一直失败也不会漏。手动放行的、标了想投的马上显示。「全部」不受影响。90 分钟够等到白天的下一轮补打。
  - 推送和桌面通知用同一个条件。推送时还在等打分的职位记进 `kv.push_held`，能显示以后由之后的某次推送补推一次。以前只看本轮入库的，藏起来的职位晚一轮打上分就会漏推。
  - 每分钟邮件检查处理了新邮件后总会调用 `notify_phone`：没有能推的职位时不发推送，但要记下还在等打分的。`notify_phone` 去掉 `new` 参数。
- 文件：`db.py`（`SCORE_WAIT_MIN`、`PENDING_SQL`、`WAITING_SQL`、`ACTIVE_SQL`）、`web.py`（`VIEWS`）、`run.py`（`NEW_SQL`、`UNPUSHED_SQL`、`count_new`、`take_new`、`notify_phone`、`gmail_poll`）、`test_core.py`（新增 `HideUnscored`，改 `PushNewJobs`）、`ARCHITECTURE.md`（1.2 补充、第 2 节、`kv` 表、5.1 视图、5.3、第 8 节「打分 / 排序」、第 9 节「打分」）、`README.md`。
- 数据：`kv` 新增键 `push_held`，第一次推送时自动写入；表结构没变，老数据不用补。`web.py` 改了，要重启 `auto-job-web.service` 才生效。
- 验证：
  - `python3 -m unittest test_core`（16 个通过）、`python3 -m unittest test_rules`（33 个通过）、`python3 docs_check.py`（通过）。
  - 在副本里逐个改坏 10 处（去掉等待条件、去掉 90 分钟兜底、放行 / 想投也要等、0 分当没分、不补推、重复推、只按 id 记、已经处理的还留着、网页和推送条件不一致）：每一处都有测试失败；不改坏时通过。
  - iPhone 尺寸的 Chrome + 正式库副本：同一个职位刚入库没分时不显示、数字少 1；打上分后出现；没分但满 91 分钟时出现并带「待打分」。
  - 推送是用假的 `push.send_all` 测的，没有真的发到手机，也没有跑真实的整轮抓取。
- 遗留：
  - #919 为什么超时没查清，失败后仍要等下一轮才补打。晚上最后一轮失败的，满 90 分钟后会带着「待打分」显示，到早上第一轮才补打和补推。
  - 改过滤规则后重新放出来的老职位（入库早就超过 90 分钟）会马上显示「待打分」，等下一轮打分。

## 已删除 / 试过放弃的方案（不要再做回来）

| 方案 | 什么时候放弃 | 为什么 |
|---|---|---|
| 本地 embedding 匹配分（Ollama + Qwen3-Embedding-0.6B + 逻辑回归，`match.py`） | 2026-11-26 | 投过的都在线以上（召回够），但线以上的 91 个仍被用户跳过，分不出"能做但这份简历过不了筛"的职位。Ollama 服务已停用、模型已删 |
| 用 Gemini API 给职位打分 | 2026-11-23 决定，2026-11-26 改为 agy | 当时不想把简历发给 Google；后来用户同意，改用 agy CLI（订阅额度，不用 API key） |
| 邮件分类单独一套 8 类（viewed / other …）再靠特例映射到职位状态 | 2026-11-27 | 两套状态对不上，修了三次都在特例上打转（"职位已关闭"一会儿不改状态、一会儿改成已投）。现在邮件直接输出职位状态，见 `db.next_status` |
| 按 `quick_apply` 标记决定投递链接跳不跳 Chrome | 2026-11-27 | 老帖子没有这个标记就判错。现在按链接去向决定 |
| SEEK 一键投链接投递页 `/job/<id>/apply` | 2026-11-27 | SEEK App 的通用链接排除了 `/job/*/apply`，iPhone 上只会开内嵌浏览器 |
| `tools: []` 的精简 agy agent + `--json-schema` | 2026-11-26 | `--json-schema` 靠 agy 的 `finish` 工具交结果，`tools: []` 没有它，会反复重试 4 轮后放弃。当时以为精简 agent 都不能用；`agy_api` 0.2.0 改成 `tools: [finish]` 就能用，现在打分用的就是这种（见下面 2026-11-30 那条） |
| 程序自己去 LinkedIn 搜这家公司的人，直接列出姓名和主页（找内推） | 2026-12-04 用户选择不做 | LinkedIn 对人员搜索盯得最紧，用抓取账号自动搜有被限制 / 封号的风险，免费账号每月还有搜索次数上限；用户以账号安全为先。改为只生成搜索链接，自己点开挑人。也没选「搜索引擎查 site:linkedin.com/in」：结果不全、常过时，还要搜索 API |
| 用 `googlegmail:///cv=<会话id>/accountId=<n>` 在 iPhone 的 Gmail App 里直接打开某一封邮件 | 2026-12-11 查过后不用 | 没自己真机测；2026 年多个项目真机实测已失效（App 报 "Failed to understand link"），`googlegmail:///search?q=` 也一样，Gmail App 也不接管 `mail.google.com` 链接。改为复制搜索词 + 打开 App |
| 抓 Indeed | 2026-12-11 决定不做（没试） | 用户问 Indeed 为什么没人联系；当时的判断：澳洲 Indeed 上的职位很多是从 SEEK / 公司官网转过来的，抓了主要是重复；反爬严。改为直接抓公司官网的招聘系统 |
| 接 Dayforce、LiveHire、SuccessFactors、iCIMS、JobAdder、Employment Hero、Recruitee 的招聘页 | 2026-12-11 试过后不做 | Dayforce 接口 403；其他几个没找到能直接用的公开职位接口（Recruitee 没找到澳洲公司的样本验证）。这些公司的职位仍可能从 SEEK / LinkedIn 来 |
| 没有公开接口的招聘系统（Dayforce、SuccessFactors、iCIMS、LiveHire、JobAdder）改用浏览器像 LinkedIn 那样点 | 2026-12-11 用户同意不做 | 库里 1070 条带官网链接的帖子（2026-12-11 统计）：Dayforce、iCIMS 0 条，SuccessFactors 6 条 3 家，LiveHire 7 条 5 家，JobAdder 11 条 7 家（多数是中介）。每个系统、每个自建站都要单独写页面脚本，改版就坏，还和 LinkedIn / SEEK 抢浏览器 profile。剩下认不出的链接多是 AI 训练零工、中介 / 聚合站、大公司自建站。改为把已支持系统里没认出的链接（Greenhouse 短链接 / 自有域名）认出来，加 Rippling 和 Amazon |
| Workable 按公司名试代号 | 2026-12-11 试过后不做 | 试几十个代号后 `apply.workable.com` 一直回 429（`retry-after: 0`，停 20 秒也不恢复）。Workable 只从链接 / 手动加 |
| 用 origin / referer 头解决 Workday 拉详情的 429 | 2026-12-11 试过 | 同一个请求带不带这些头都是时好时坏，限流是按 IP、跨公司的。改为被限流就同一系统剩下的下一轮再拉 |
| 抓 HiringCafe（hiringcafe.com） | 2026-12-11 试过后不做 | curl 直接 403；Playwright 控制的真 Chrome 首页偶尔能过，搜索页（`/classic?searchState=`）和 `/jobs/<关键词>` 弹 Cloudflare 人机验证（勾选框），不能自动点；老接口 `/api/search-jobs` 已不是现在的搜索方式（结果在页面 `__NEXT_DATA__` 里）；robots.txt 禁止 `?searchState=` / `?page=`。用户决定不接。没试过的路：在专用 profile 里手动过一次验证再让脚本沿用 |
| 按招聘系统（Workday / Oracle / SuccessFactors / PageUp）或同时开着的职位数判断大厂 | 2026-12-11 用户否决（没做） | 用户说的大厂是「澳洲叫得上名字的公司」（Amazon、Google、四大、Kmart、Officeworks、Chemist Warehouse……），和用什么招聘系统无关。改为手写名单 + 网页增删、按公司名完整匹配 |
| 整轮抓完才统一打分 | 2026-11-26 | LinkedIn 一轮 7–10 分钟，新职位要等很久才有分数。改成后台边抓边打 |
| 底部弹层用 JS 跟手指（touchmove 改 transform） | 2026-11-25 | 几种调法在 iPhone 上都发涩（每帧等主线程、Safari 网页限 60 帧）。改用原生 scroll-snap |
| LinkedIn remote 参数 `f_WT=2`、关键词里写 "remote" | 2026-11-23 | `f_WT=2` 被新版页面删掉；关键词只是相关度加权。改用 `f_SAL` + 卡片地点筛 |
| 把日常 Chrome 的 cookie 拷进抓取 profile | 2026-11-22 | SEEK Auth0 refresh token 轮换，两边一起被登出。改用专用 profile 单独登录 |
| Gmail 邮件分类改用 agy | 2026-11-27 讨论后不做 | API 一次约 1 秒，agy 约 10 秒；面试邀请要及时推送；会和打分抢额度。成本可以忽略（11 月 77 次调用约 0.026 美元） |
| 手动维护的固定 scorer agent（`~/job-match/.agents/agents/scorer/agent.md`） | 2026-11-28 | agent 正文和 AGENTS.md 是两个来源，又在仓库外；改用 `agy_api` 按 system 内容自动生成 agent |
| LinkedIn 登录模式按时间排序（`sortBy=DD`）/ 缩短时间窗（`f_TPR=r7200`），或改用不登录模式高频找新职位 | 2026-11-28 试过后不做 | 新版搜索页 `/jobs/search-results/` 两个参数都不认：带不带 `sortBy=DD`、窗口 24h 还是 2h，第一页 25 张卡完全一样（实测 3 次页面加载）。不登录模式按时间排序，但高频跑有封号 / 限 IP 风险，用户要求稳妥，不做 |
| `score.py` 直接 import 仓库外的插件目录（`~/.claude/...` 或 `~/agy-plugin-cc`） | 2026-11-28 讨论后不做 | systemd 定时任务依赖仓库外的文件：插件升级、挪位置、换电脑后打分会静默停掉（打分失败只打日志）。改为复制一份 `agy_api.py` 进仓库 |

---

## Score with agy's --json-schema: sync agy_api to 0.2.1
2026-11-30 · f85e4bb
- 起因：源仓库 `~/agy-plugin-cc` 的客户端升到 0.2.0，推翻了"精简 agent 不能用 `--json-schema`"的结论：它靠的是 agy 的 `finish` 工具，agent 写 `tools: [finish]` 就能用。用户要求把副本同步过来。同步 local-life-app 时又发现 agy 超时会被误报，源仓库修成 0.2.1，这里在提交前一起同步。
- 改了什么：
  - `agy_api.py` 整个覆盖成 0.2.1（先同步 0.2.0，再同步 0.2.1），文件头保留两行来源说明（和 0.1.0 一样，这两行替换了源文件的 `#!` 行），其余和源文件相同。
  - 打分的调用代码没变，行为变了：`score.SCHEMA` 经 `--json-schema` 传给 agy，用户消息里不再有 JSON 格式要求。agy 按 schema 校验，不合格就让模型在同一轮里重答；结果取 `structured_output`，不再从回复文字里解析 JSON。没有 `structured_output` 或缺字段时，在同一对话里再要一次，还不行就抛 `AgyError`，这个职位记失败（和以前一样留给下一轮）。
  - 超时（0.2.1）：agy 到了 `--print-timeout` 仍报 `SUCCESS`，只有 `finished_reason: "print_timeout"` 说明是超时。现在直接抛 `AgyError("超时（Ns）")`，不重答，这个职位记失败。0.2.0 会误报「没有调用 finish」，还可能再调一次，一个职位最多等约两个 `TIMEOUT`。
  - `score.py` 的两处注释（文件开头、`score_one`）改成新的说法。
- 文件：`agy_api.py`、`score.py`（只改注释）、`ARCHITECTURE.md`（第 2 节模块、3.2、5.3、第 7 节 agy、第 8 节「agy 调用方式」、第 9 节打分）、`README.md`、本文件顶部「已放弃的方案」里 `--json-schema` 那一行。
- 数据：无（表结构和已有分数都没动）。仓库外：带 schema 的调用用新目录 `~/.cache/agy-api/<哈希>/`（哈希算的是 `"finish\0" + system`），里面的 agent.md 是 `tools: [finish]`。
- 验证（agy 1.5.20，职位 #640，`gemini-4-neon-medium`；都是只读打开 `jobs.db`，没有写库）：
  - 0.2.0 和 0.2.1 各做一遍：副本和源文件 `diff`，只差文件头；`python3 -m unittest test_core`（11 个通过）、`python3 -m unittest test_rules`（33 个通过）、`python3 docs_check.py`（通过）。
  - 正常打分（0.2.0 时真调一次 `score.score_one`，0.2.1 没有重测）：没有错误，90 分、track `ai`，六个字段齐全，有 `structured_output`，1 轮、4949 token（输入 3997）、16.3 秒。
  - 超时（0.2.1，临时脚本把 `score.TIMEOUT` 设成 2，真调一次 `score.score_one`）：agy 返回 `SUCCESS` + `finished_reason: "print_timeout"`、没有 `structured_output`；结果是 `(640, None, "超时（2s）")`，只启动了一次 agy，共 5.9 秒。
- 遗留：
  - 没有真的触发过"agy 校验不合格后重答"和"没超时但没有 `structured_output`"这两种情况；`test_core.ScoreOne` 用的是假的 `generate_json`，也测不到客户端内部。
  - 没有实测正式的 240 秒超时；重答那次调用才超时、`subprocess` 自己的超时兜底也没有触发过。
  - 只真调了一个职位，没有和旧做法对比分数，也没有测 3 个并发。

## Opening a job from a push no longer leaves a blank page when you go back
2026-11-28 · 94bc877
- 起因：用户在 iPhone 上点推送，自动打开了某个职位的详情，点左上角返回后整页变白，刷新还是白，彻底重启 App 才恢复。
- 改了什么：从通知点进来（`/?job=`）自动打开的详情不再 `history.pushState`，关闭时也不 `history.back()`，只关面板。用户自己点开的详情照旧压一条历史记录（`detailPushed` 记录这条是不是本页压的），左滑 / 返回键照旧。
- 原因（推断，没在 iPhone 上复现）：页面启动时没有用户点击就压了一条记录，iOS 会跳过这类记录，`history.back()` 于是退出了整个页面，回到通知打开窗口时的空白起始页。截图里的返回键是灰的、底部是系统内嵌浏览器的工具栏，和这个推断一致。
- 文件：`static/index.html`（`openJob`、`closeDetail`、启动时的深链接）、`ARCHITECTURE.md`（第 12 节「推送 / 手机」）。
- 数据：无。
- 验证：桌面 Chrome 手机尺寸下：打开 `/?job=746` → 点返回，面板关上、仍在列表页；手动打开职位 → 点返回，和用 `history.back()`（模拟左滑）都能关面板、不离开页面。**没有在 iPhone 上验证**，要用户下次点推送后试一次。
- 遗留：通知点进来的详情不能用左滑手势关。

## Push counts only jobs still waiting in the 新 list, not closed jobs pulled in by rejection emails
2026-11-28 · 8a84b31
- 起因：用户反馈"一直收到推送，但是看不到任何新增的职位"。查日志：15:47 和 19:08 两次邮件检查在被拒推送之外各推了一条"1 个新职位"，19:10 的整轮抓取又推了一次。这几个"新职位"是 `email_lookup` 按拒信从 LinkedIn 补抓的（#731 The Onset、#736 Halcyon Knights），入库就是 closed，网页上只在「已结束」，「新」里找不到。#736 是在 19:07 那轮抓取进行中被邮件检查建的，所以按 `created_at >= t0` 被整轮又算了一次。
- 改了什么：推送和桌面通知里的"新职位"只算 `run.NEW_SQL`（`filtered=0` 且状态 new / shortlisted，等于网页 `web.VIEWS["active"]`），整轮抓取和每分钟邮件检查两条路径都改。日志行"这一轮新增（未过滤）N 个"改为"这一轮新增（待看）N 个"。推送标题里的数字以实际列出的职位为准；列表为空时不推新职位，但出错推送照发。
- 文件：`run.py`（`NEW_SQL`、`count_new`、`notify_phone`）、`test_core.py`（新增 `PushNewJobs`）、`ARCHITECTURE.md`（1.2 补充、1.3、第 12 节「推送 / 手机」）。
- 数据：无。
- 验证：`python3 -m unittest test_core`（11 个通过）；把 `run.py` 退回旧版时 `PushNewJobs` 失败；`python3 -m unittest test_rules` 通过；`python3 docs_check.py`。
- 遗留：被拒推送本身照旧（按邮件分类推）。

## Score through agy_api, a copy of the agy-plugin-cc client; AGENTS.md becomes the system instruction
2026-11-28 · bc2f3d4
- 起因：用户要把"把 agy 当干净的 Gemini API 用"的做法做成通用的，给别的项目（local-life-app 的热量估算）也用。于是从 `score.py` 抽出来，放进新仓库 `~/agy-plugin-cc`（Claude Code 插件 `agy@agy-plugin-cc`，skill `agy-api`），这里改为用它的副本。
- 改了什么：
  - `score.score_one` 改调 `agy_api.generate_json`。AGENTS.md 从"拼在用户消息开头"改为 **system 指令**（写进 `agy_api` 自动生成的精简 agent 正文）；用户消息只有职位信息、JD 和 JSON 格式要求，从 stdin 传。
  - 每个职位仍是一个新对话（不复用 conversation_id）。
  - 新增：返回的 JSON 解析不了或缺字段时，在同一对话里让它重答一次（之前直接记失败，等下一轮）。
  - agy 调用带 `--project auto-job`（只用来在 agy 历史里归类）。
  - `score.check` 不再检查 `~/job-match/.agents/agents/scorer/agent.md`，只检查 agy 和 AGENTS.md。
  - 去掉 `score._parse`、`AGY`、`AGENT`（移到 `agy_api`）。
- 文件：`agy_api.py`（新，副本 0.1.0，文件头写明来源）、`score.py`、`test_core.py`（新增 `ScoreOne`：system / prompt 分工、`--project`、分数截断、track 不对和 `AgyError` 记失败）、`ARCHITECTURE.md`（第 2 节模块、3.2 仓库外文件、3.3、3.4 环境变量 `AGY_BIN` / `AGY_API_MODEL` / `AGY_API_HOME`、5.3、第 7 节 agy、第 8 节「agy 调用方式」、第 9 节打分规则）、`README.md`、`README.zh-CN.md`。
- 数据：无（表结构和已有分数都没动）。仓库外：新增 `~/.cache/agy-api/<哈希>/.agents/agents/raw/agent.md`（正文 = AGENTS.md 全文，权限 600）；`~/job-match/.agents/agents/scorer/agent.md` 已不用，**还没删**（删除操作被权限拦下，留给用户手动删）。
- 验证：`python3 -m unittest test_core`（10 个通过）、`python3 -m unittest test_rules`（33 个通过）、`python3 docs_check.py`（通过，13 个环境变量）；真调一次 `score.score_one`（职位 #733，只读不写库，不和旧分数比较）：没有错误，返回格式正确，1 轮、5376 token（输入 4595）、10 秒。
- 遗留：
  - AGENTS.md 从用户消息挪到 system，分数可能和以前有偏差，按用户要求**没有做新旧分数对比**。
  - `~/.cache/agy-api/` 下的旧目录不会自动清理（每改一次 AGENTS.md 多一个约 13 KB 的目录）。
  - `agy_api.py` 要和源仓库手动同步。

## Project docs: ARCHITECTURE, CHANGELOG, CLAUDE.md with automatic doc checks
2026-11-27 ·
- 起因：对话一长就会忘掉前面的决定，改一处漏一处（两套状态、投递链接 4 种情况、老数据缺字段都是这样出的问题）。用户要一份"项目现在是什么样"的文档和一份修改记录。方案先由 Claude 和 agy 各自独立提出，合并后由 Codex（gpt-6.2-sol，high）对照代码和这几天的问题审查。
- 改了什么：
  - 新增 `ARCHITECTURE.md`：系统总览、执行顺序和真实约束、模块、仓库外的东西、逐列数据字典（`extra` 各来源的键、从哪天起有、补没补）、状态机、接口、外部依赖、联动清单（带预期结果）、不能破坏的规则、验证手册、已知限制。
  - 新增本文件，补写全部历史提交。
  - 新增 `CLAUDE.md`：每次对话自动加载，规定改代码前读什么、提交时更新什么。
  - 新增 `docs_check.py`：把文档里的表、列、状态、打分类别、过滤规则名、接口、环境变量、模块、提交标题和代码逐项对比。
  - `docs_check.py` 加篇幅提醒（只提示不拦）：ARCHITECTURE.md 超过 1000 行、第 12 节某个子系统超过 150 行。讨论过按模块拆成多份文档（参考 Uber 的分层加载），现在不拆：只有 20 个代码文件，最容易漏的是跨模块的联动，拆开反而分散；到阈值再拆，联动清单和第 9 节始终留在主文档。
  - 新增 `hooks/pre-commit`、`hooks/commit-msg`（`git config core.hooksPath hooks` 启用）：改了代码没改 CHANGELOG、或 `docs_check.py` 不通过、或提交标题不在 CHANGELOG 里时拒绝提交。
  - 新增 `test_core.py`（进 git，不依赖个人规则）：`next_status` 表格测试、后台打分"最后一刻进来的职位"测试、两个连接并发写入测试。
  - 新增 `checks/ui_check.mjs`：网页脚本语法、页面启动无报错、投递链接每种情况。
  - 删除 `DONE.md`、`PITFALLS.md`：现状并入 ARCHITECTURE.md，规则并入第 9 节，历史并入本文件。
  - 修 bug：邮件补抓走 LinkedIn 建出来的帖子没有记 `quick_apply`（写文档核对 extra 各来源时发现）。
  - `gmail_sync.py` 模块说明里过时的状态规则改成指向 `db.next_status`。
  - README 改链接；"改 static 要重启网页"的说法改正（页面每次请求都从磁盘读，只有改 `web.py` 要重启）。
  - 文档初稿写完后再交给 Codex（gpt-6.2-sol，high）对照代码核对，按它的意见：
    - 修 bug：合并职位后 SQLite 复用被删的最大 id，后台打分可能把旧职位的分数写到新职位上。`score._save` 改成按 id + created_at 更新，`Background._seen` 也按这两个键记（Codex 在内存库里复现过）。
    - 改正文档里约 20 处和代码不符的细节（`visa_note` 是 tag、哪些失败不算 run 错误、Gemini 失败时游标照样推进、`extra` 哪些地方会改已有帖子、接口细节等），补了联动清单（合并后 id 复用、自动任务和手动操作同时改一条数据）和第 11 节已知限制。
    - 钩子改为核对暂存区快照（以前核对的是工作区）；除 `*.md` 外改任何文件都要求 CHANGELOG；提交标题按 git 的算法取。
    - `docs_check.py`：CHANGELOG 按完整的 `## 标题` 行核对（以前是子串）、`GET /` 不再写死、环境变量也认 `os.getenv` 和单引号、模块表反向检查已删除的文件（不进 git 的文件除外）、核对过滤规则和打分类别的中文名。
    - 测试改成在对应 bug 回来时一定失败：每个测试都把 bug 临时加回去验证过（去掉最后一遍检查、去掉 BEGIN IMMEDIATE、只按 id 写分数、EMAIL_STATUSES 少一个、关闭邮件结束面试中的申请）。
    - `ui_check.mjs`：核对完整地址和按钮文字；主要 4 种情况在库里找不到时算失败；加了"按邮件建的职位"和"不知道是不是一键投但有官网链接"两种情况；每段脚本单独检查语法。
  - 改正 `index.html` 里一条错误注释：自动重新加载后打开着的详情会关掉（之前注释说会重新打开）。
- 文件：ARCHITECTURE.md、CHANGELOG.md、CLAUDE.md、docs_check.py、hooks/、test_core.py、checks/ui_check.mjs、score.py、email_lookup.py、gmail_sync.py、static/index.html（只改注释）、README.md、README.zh-CN.md；删除 DONE.md、PITFALLS.md
- 数据：无
- 验证：`docs_check.py` 通过，并故意改坏文档（删一列、改错接口名）确认会报错；`test_core` 7 个测试通过，5 个 bug 逐个加回去都能测出来；`test_rules` 通过；`ui_check.mjs` 对正式服务通过（8 种情况，库里没有"不知道是不是一键投但有官网链接"的职位）；`node --check` 能抓到重复的 `const`；两个钩子做过语法检查和提交标题提取测试；篇幅提醒用加长的快照试过会报出来。
- 遗留：ARCHITECTURE.md 第 11 节列出的已知限制都没修（撤销检查不是原子的、`--reprocess` 不拿锁、浏览器 profile 没有跨进程锁、测试隔离不完整、取全文 404 会中断同步）。

## Open quick-apply jobs in the SEEK / LinkedIn app; choose Chrome by link destination
2026-11-27 · f1dc1c4
- 起因：用户反馈一键投也跳到了 Chrome；之后 SEEK 一键投在 iPhone 上打开的是内嵌浏览器而不是 SEEK App。用户指出投递按钮一共 4 种情况，每次都只改了其中几种。
- 改了什么：iPhone 上按链接去向决定怎么打开：去 SEEK / LinkedIn 的用普通 https（有 App 就开 App），去公司官网的才用 `googlechromes://`。SEEK 一键投改链接职位页 `/job/<id>`（SEEK 的 apple-app-site-association 写了 `NOT /job/*/apply`）。`apply_url` 只存外部投递的官网地址。
- 文件：static/index.html、seek.py、email_lookup.py、DONE.md、PITFALLS.md
- 数据：给 108 条缺 `quick_apply` 的老 SEEK 帖子补标记（补完 61 条一键投、60 条外部，2 条查不到）；给 12 条 LinkedIn 不登录模式老帖子补标记（11 条补上，1 条被 429 限流）；删掉 SEEK 一键投帖子上残留的 `/apply` 形式的 `apply_url`。
- 验证：从库里每种情况各挑一个真实职位（#234、#606、#543、#589、#259、#85），在模拟 iPhone 和电脑上检查按钮地址和打开方式，页面无报错。是否真的拉起 App 需要真机确认，电脑上测不了。
- 遗留：LinkedIn 那 1 条没补上。

## One status model for jobs and emails
2026-11-27 · ea27c52
- 起因：一封"职位已关闭"邮件建出来的职位停在「新」；第一次修改成「已投」（错的），第二次改成「已关闭」。用户指出邮件分类和职位状态是两套对不上的东西，要么一一对应、要么统一。
- 改了什么：邮件分类直接输出职位状态（`db.EMAIL_STATUSES`：applied / assessment / interview / offer / rejected / closed；NULL = 没认出来，不改状态）；Gemini JSON 直接返回 `status`；所有状态变化走 `db.next_status`；网页邮件标签用职位状态的中文名。"职位已关闭"只结束还没进测评 / 面试的申请。
- 文件：db.py、gmail_sync.py、llm.py、email_lookup.py、web.py、run.py、static/index.html、DONE.md
- 数据：`emails.category` 改名 `status`，`viewed` / `other` 改成 `applied`（`db.connect` 迁移）。迁移前备份在 scratchpad 的 `jobs.backup-before-status.db`（临时目录，可能已被清理）。#598 先后被手动改成 applied、closed，时间线各记了一条说明。
- 验证：`test_rules.EmailStatus` 9 种转换；规则分类"已查看 → applied"、"已关闭 → closed"；迁移后邮件状态分布 applied 63 / rejected 7 / closed 3 / NULL 6；iPhone 尺寸下 #598 邮件标签显示「已关闭」；跑了一次 Gmail 同步。

## English README; keep the Chinese one as README.zh-CN.md
2026-11-27 · 06a0190
- 起因：用户要英文 README，中文保留。
- 改了什么：README.md 改成英文，原中文版另存 README.zh-CN.md，互相链接；补上 `email_lookup.py`；注明 `searches.toml` / `filters.toml` 不进 git。
- 文件：README.md、README.zh-CN.md
- 数据：无

## Background scorer: scan once more after scraping ends
2026-11-27 · b7d2c2e
- 起因：手动跑 SEEK 时新增的 1 个职位没有被打分。
- 改了什么：`score.Background._loop` 收到停止信号后再查最后一遍。
- 文件：score.py
- 数据：漏掉的 #608 手动补打（0 分）。
- 验证：数据库副本上模拟"抓取结束前 1 秒进来一个职位"，能打上分。
- 遗留：这个 bug 是上一次加后台打分时引入的，当时只测了"中途进来的职位"。

## Mark a job applied when an application email arrives for it
2026-11-27 · c403d22
- 起因：邮件补抓按"职位已关闭"邮件建的职位停在「新」，还显示"不投 / 已投"按钮。
- 改了什么：viewed / closed / other 邮件把 new / shortlisted / skipped 的职位改成 applied。**这是错的修法**，下一个提交（One status model…）改正。
- 文件：gmail_sync.py
- 数据：#598 改成 applied。

## Take the write lock up front when ingesting a posting
2026-11-27 · f0c4b2d
- 起因：10:06 那轮 SEEK 开始 6 秒就报 `database is locked`，整轮中断，网页顶部一直标红。
- 改了什么：`Ingestor.add()` 不在事务里时先 `BEGIN IMMEDIATE`。原因：审查修复（0630b33）加的 SAVEPOINT 让"先读后写"在延迟事务里进行，升级写锁时别的连接在写就立刻报错，不走 30 秒等待；新加的后台打分让撞上的概率变大。
- 文件：ingest.py、PITFALLS.md
- 数据：无
- 验证：新增并发测试（另一个连接占着写锁时 add 等它释放），旧代码立刻失败、新代码通过；之后手动跑 SEEK，73 条正常。

## Score new jobs in the background while scraping; auto-reload stale pages
2026-11-26 · 72fbeb3
- 起因：用户看到新职位很久都没有分数——打分在一轮抓取（7–10 分钟）结束后才统一进行。另外手机上的 PWA 一直跑旧代码，「待打分」标签没出现。
- 改了什么：`score.Background` 每 5 秒查一次新入库的待打分职位，最多 3 个并发；`run.py` 推送前等它打完。`/api/summary` 返回 `ver`（index.html 修改时间），页面发现变了就重新加载（输入中、开着弹层时不加载）。
- 文件：score.py、run.py、web.py、static/index.html、DONE.md
- 数据：无
- 验证：数据库副本上模拟抓取中途进来新职位，两个都打上分；版本检查测了三种情况（没更新不重载、更新后重载一次、之后不再重载）。
- 遗留：没测"最后一刻进来的职位"，后来出了 bug（见 Background scorer: scan once more…）。

## Open job links in the Chrome app on iOS; show a pending-score chip
2026-11-26 · 577dc42
- 起因：主屏幕 PWA 里点职位链接开在系统内嵌浏览器，用户要在 Chrome App 里打开；用户看到一个新职位没有分数。
- 改了什么：iPhone 上职位 / 投递链接改成 `googlechromes://`；没打分的待处理职位显示「待打分」。
- 文件：static/index.html
- 数据：无
- 遗留：一键投也被改成了跳 Chrome（错的），f1dc1c4 改正。改的时候新加的 `isIOS` 和已有变量重名，整页脚本报错，部署前测出来修掉了。

## Score with a minimal agy agent to drop the built-in system prompt
2026-11-26 · 5454f97
- 起因：用户问能不能屏蔽 agy 自带的提示词（只回 "ok" 也要 1 万 token）。
- 改了什么：`~/job-match/.agents/agents/scorer/agent.md`（`excludeDefaultComponents: true`，不带工具）；`score.py` 用 `--agent scorer`，把 AGENTS.md 放进消息；不用 `--json-schema`，JSON 格式写在提示里自己解析。
- 文件：score.py、DONE.md、PITFALLS.md
- 数据：无
- 验证：6 个职位实测：1 轮、约 5k token（原来 15–17k）、10–16 秒，分数和之前一致。

## Score jobs with agy instead of local embeddings; quick apply and direct apply links
2026-11-26 · 7e1b73f
- 起因：embedding 打分效果差（分不出"能做但简历过不了"的职位）；用户要用 agy 打分、同意发送完整简历；要 SEEK 的 Quick apply 也抓下来；要能直接跳到投递页，不用再去网站里点。
- 改了什么：
  - `score.py`：按 `~/job-match/AGENTS.md`（简历 + 规则）打 0–100 分和四类 track；普通开发类没有一键投的排序减 25 分。打分规则和用户反复讨论过：核心是"这份简历不改叙事能不能过 ATS"，同生态缺口不扣分，没写工资不扣分。
  - 删除 embedding 打分（`match.py`、`job_vectors`、`match_score` / `match_high`）。
  - LinkedIn Easy Apply 和 SEEK Quick apply 统一叫 `quick_apply`（「一键投」）。
  - 官网链接：LinkedIn 登录模式读 safety/go 链接；SEEK 用 `seek_links.mjs` 登录后打开投递页记下跳转地址。
  - 网页：卡片显示分数，详情显示「匹配度」。
  - 同一提交里还有前一次会话留下的网页修复：所有请求加超时（查看 15 秒、修改 20 秒），点开职位时详情立刻打开显示加载中、失败可重试（起因：4G + Tailscale 下点职位后整个页面像卡死）。
- 文件：score.py、run.py、db.py、web.py、seek.py、seek_links.mjs、linkedin.mjs、linkedin_guest.py、email_lookup.py、ingest.py、static/index.html、文档；删除 match.py
- 数据：`db.connect` 删掉 embedding 的表和列、`easy_apply` 改名 `quick_apply`；迁移前备份在 scratchpad 的 `jobs.backup-before-agy.db`（临时目录）。待处理的 13 个职位打了分；待处理里的 SEEK 帖子补了 `quick_apply`；3 个 LinkedIn 外部投递职位补了官网链接。系统层面：停用 Ollama 服务、删除模型和 `/etc/systemd/system/ollama.service.d`。
- 验证：agy 额度和速度实测（单个 12–20 秒，3 并发不限速，约 36 次调用用掉 5 小时额度的 5%、每周额度的 1%）；30 个职位的分数和用户实际选择基本一致；手机尺寸截图检查列表和详情。

## Fully remove sheet scroll layer when closed (iOS touch freeze)
2026-11-26 · cc55ae4
- 起因：用户在列表里点开一个职位后整个 App 卡住，重新打开才恢复。
- 改了什么：底部弹层的全屏滚动层关闭时 `display:none`（之前只是 `visibility:hidden`，iOS 上可能仍吃掉触摸）。
- 文件：static/index.html、PITFALLS.md
- 遗留：用户补充"蓝色选中效果出现后卡死"，后来判断更可能是请求没有超时，修复并入了 7e1b73f。

## Fix data-loss and race bugs from full code review
2026-11-26 · 0630b33
- 起因：Codex（gpt-6.2-astra，low）全仓审查。
- 改了什么：（同一提交里还带进了底部弹层改用原生 scroll-snap 的改动，见 Block companies… 一条。）入库单条失败整条回滚（SAVEPOINT）、合并带邮件 / 向量的职位、`--rebuild` 可回滚、Gmail 只有 404 才跳过且失败不推进游标、history 失效按上次成功时间回补、邮件事件用收信时间、补抓不覆盖手动处理且只补有职位名的邮件（出错 6 小时后重试）、无关邮件只存 id、写请求要求同源 Origin、请求体大小和读超时、推送订阅只收浏览器厂商地址、合并参数校验、撤销带期望状态（409）、详情 / 列表只用最后一次请求的响应、左滑提交失败恢复卡片、拉黑名单加锁、故障推送送达后才冷却、私人文件 600 + `UMask=0077`。
- 文件：ingest.py、gmail_sync.py、email_lookup.py、web.py、push.py、rules.py、notify_failure.py、static/index.html 等
- 验证：新增回滚、合并带引用、Gmail 超时等测试。
- 遗留：审查里有意不修的项：网页鉴权依赖 Tailscale ACL、Gemini 显式开关等。**这次加的 SAVEPOINT 后来引出了 database is locked（f0c4b2d 修）。**

## Block companies from the UI, swipe-down to close sheets
2026-11-25 · 193bde8
- 起因：用户要能拉黑公司（比如 Jobgether）；底部弹层只能点外面关，不能往下拉。
- 改了什么：详情「⋯」→ 拉黑公司（`blocked_companies.json`，按修改时间自动重读），「我的」页可取消；底部弹层可下拉关闭。
- 文件：rules.py、ingest.py、web.py、static/index.html、.claude/launch.json 等
- 遗留：这一版是 JS 跟手指的下拉关闭，手感发涩，几次 JS 调整用户都不满意。改用原生 scroll-snap 的版本没有单独提交，随 0630b33 一起进了仓库。

## Local match scoring, 我的 profile tab, swipe-to-skip, stricter visa filter
2026-11-25 · b60dab0
- 改了什么：本地 embedding 打分（已于 2026-11-26 删除）；「我的」页（点一行复制投递用的个人信息）；待处理左滑不投 + 撤销；「想投」按钮去掉；修左滑时列表重绘卡住；LinkedIn 卡片职位名带 "(Verified job)" 时公司 / 地点错位；职级豁免支持例外；签证规则扩写（要求公民 / NV1 / NV2 / AGSVA 等的直接过滤）。
- 文件：match.py（已删）、web.py、static/index.html、linkedin.mjs、rules.py、文档

## Fix run.py crash on startup and push an alert when a scheduled run crashes
2026-11-25 · 0f0aa7f
- 起因：`run.py` 用了 `rules.config_path()` 却没 import，每次定时抓取一启动就崩，自己的"出错推送"也走不到。
- 改了什么：补 import；已处理并推送过的错误退出码改 2（systemd 视为成功）；新增 `notify_failure.py`（OnFailure 调用，同一单元每小时最多推一次）。
- 文件：run.py、notify_failure.py

## Job search scraper: SEEK + LinkedIn ingest, rule filters, Gmail sync, PWA with push
2026-11-25 · 505527d
- 初始版本：SEEK 接口、LinkedIn 登录 / 不登录两种模式、规则过滤、跨平台去重、Gmail 只读同步 + 规则 / Gemini 分类、邮件补抓、网页 + PWA + Web Push、systemd 定时任务。2026-11-22 起开始跟踪（Gmail 第一次只同步当天）。
