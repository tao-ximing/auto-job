// 网页检查（只发 GET 请求，可以对正式服务跑）：
//   1. static/index.html 里每段内联脚本都能通过语法检查（曾经因为重复的 const 整页脚本报错）
//   2. iPhone 和电脑尺寸下页面能启动、列表能画出来、没有脚本报错
//   3. 投递按钮：ARCHITECTURE.md 5.6 那张表的每种情况，从库里各找一个真实职位，核对按钮文字、地址和打开方式
//   4. 详情里的「复制」按钮复制完整 JD（多来源的第二个也试）
//   5. 详情里「找人内推」的三个 LinkedIn 人员搜索链接、公司名清理，中介帖的提示
//   6. 「打开邮件」：电脑上开网页版那一封；iPhone 上复制搜索词再打开 Gmail App
//   7. 设置里的「官网公司名单」能打开，条数和 /api/ats 一致
//
// 用法：node checks/ui_check.mjs [http://127.0.0.1:8765]
import { createRequire } from 'module';
import { execFileSync } from 'child_process';
import fs from 'fs';
import os from 'os';
import path from 'path';

const require = createRequire(import.meta.url);
const { chromium, devices } = require(process.env.PW_PATH || `${os.homedir()}/.npm-global/lib/node_modules/playwright`);
const BASE = process.argv[2] || 'http://127.0.0.1:8765';
const errors = [];
const fail = (msg) => { errors.push(msg); console.log('  ✗ ' + msg); };
const ok = (msg) => console.log('  ✓ ' + msg);

// ── 1. 内联脚本语法：每段单独当普通脚本检查 ──
const html = await (await fetch(BASE + '/')).text();
const scripts = [...html.matchAll(/<script(?![^>]*\bsrc=)([^>]*)>([\s\S]*?)<\/script>/g)];
if (!scripts.length) fail('index.html 里没有找到内联脚本');
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ui-check-'));
try {
  scripts.forEach(([, attrs, code], i) => {
    const file = path.join(tmpDir, `inline${i}.${/type=["']?module/.test(attrs) ? 'mjs' : 'cjs'}`);
    fs.writeFileSync(file, code);
    try { execFileSync(process.execPath, ['--check', file], { stdio: 'pipe' }); }
    catch (e) { fail(`第 ${i + 1} 段内联脚本语法错误：\n${e.stderr}`); }
  });
} finally { fs.rmSync(tmpDir, { recursive: true, force: true }); }
if (scripts.length && !errors.length) ok(`内联脚本语法（${scripts.length} 段）`);

// ── 3 用到的数据：每种情况找一个职位 ──
const jobs = await (await fetch(BASE + '/api/jobs?view=all')).json();
const SRC = { seek: 'SEEK', linkedin: 'LinkedIn', ats: '官网', email: 'Gmail' };
// 预期：用哪个地址、iPhone 上是不是去 Chrome、按钮文字（和 ARCHITECTURE.md 5.6 一致）
const expect = p => {
  const dest = p.quick_apply ? p.url : (p.apply_url || p.url);
  const platform = /^https:\/\/([^/]+\.)?(seek\.com|seek\.com\.au|linkedin\.com)\//.test(dest);
  const label = p.quick_apply ? `一键投（${SRC[p.source]}）` : p.apply_url ? '去官网投递' : `在 ${SRC[p.source]} 打开`;
  return { dest, platform, label };
};
const cases = [  // [名字, 条件, 必须有]
  ['SEEK 一键投', p => p.source === 'seek' && p.quick_apply === true, true],
  ['LinkedIn 一键投', p => p.source === 'linkedin' && p.quick_apply === true, true],
  ['SEEK 外部投递，有官网链接', p => p.source === 'seek' && p.quick_apply === false && p.apply_url, true],
  ['LinkedIn 外部投递，有官网链接', p => p.source === 'linkedin' && p.quick_apply === false && p.apply_url, true],
  ['SEEK 外部投递，没有官网链接', p => p.source === 'seek' && p.quick_apply === false && !p.apply_url, false],
  ['LinkedIn 外部投递，没有官网链接', p => p.source === 'linkedin' && p.quick_apply === false && !p.apply_url, false],
  ['不知道是不是一键投，没有官网链接（老帖子）', p => p.source !== 'email' && p.quick_apply == null && !p.apply_url, false],
  ['不知道是不是一键投，有官网链接', p => p.source !== 'email' && p.quick_apply == null && p.apply_url, false],
  ['按邮件建的职位', p => p.source === 'email', false],
  ['官网招聘系统的职位', p => p.source === 'ats', false],
].map(([name, pred, required]) => {
  for (const j of jobs) { const p = j.postings.find(pred); if (p) return { name, required, id: j.id, post: p, ...expect(p) }; }
  return { name, required, id: null };
});
if (jobs.length >= 1000) console.log('  注意：/api/jobs 最多返回 1000 条，只在这些职位里找样本');
for (const c of cases) if (!c.id && c.required) fail(`库里找不到「${c.name}」的职位，这种情况没法验证`);

const browser = await chromium.launch({ channel: 'chrome' });
for (const dev of ['iPhone 13', 'Desktop Chrome']) {
  console.log(`== ${dev}`);
  const page = await (await browser.newContext({ ...devices[dev] })).newPage();
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));

  // ── 2. 启动 ──
  await page.goto(BASE + '/');
  try {
    await page.waitForSelector('#tabbar button', { timeout: 10000 });
    await page.waitForFunction(() => document.querySelector('#list')?.children.length > 0 || /没有|暂无/.test(document.querySelector('#list')?.textContent || ''),
                               null, { timeout: 10000 });
    ok('页面启动、列表画出来了');
  } catch { fail(`${dev}：页面没启动（标签栏或列表没出现）`); }

  // ── 3. 投递按钮 ──
  const ios = dev.startsWith('iPhone');
  for (const c of cases) {
    if (!c.id) { console.log(`  - ${c.name}：库里没有这种职位，跳过`); continue; }
    await page.goto(`${BASE}/?job=${c.id}`);
    await page.waitForSelector('.link-btn:not([data-ref])', { timeout: 10000 }).catch(() => {});
    const detail = await (await fetch(`${BASE}/api/jobs/${c.id}`)).json();
    const btns = await page.$$eval('.link-btn[data-pi]', a => a.map(x => ({ href: x.getAttribute('href'), target: x.getAttribute('target'),
                                                                   label: x.querySelector('.src')?.textContent, q: x.dataset.mailQ, pi: x.dataset.pi.split(',').map(Number) })));
    const pi = detail.postings.findIndex(p => p.source === c.post.source && p.url === c.post.url);
    const b = btns.find(x => x.pi.includes(pi));
    if (!b) { fail(`${dev} ${c.name} #${c.id}：找不到按钮`); continue; }
    // 和别的来源合成一个「去官网投递」的：按钮用的是别的来源的官网地址，只查它也去官网（iPhone 上走 Chrome）
    const merged = b.pi[0] !== pi;
    const isPlat = u => /^https:\/\/([^/]*\.)?(seek\.com|seek\.com\.au|linkedin\.com)\//i.test(u);
    const official = u => !isPlat(u) && !/^(googlegmail:|https:\/\/mail\.google\.com)/.test(u);
    // 按邮件建的职位：iPhone 上复制搜索词后打开 Gmail App（googlegmail://，搜索词在 data-mail-q）
    const gmailApp = ios && c.post.source === 'email';
    const want = !ios ? c.dest : gmailApp ? 'googlegmail://' : c.platform ? c.dest : c.dest.replace(/^https:\/\//, 'googlechromes://');
    const problems = [];
    if (gmailApp && !/^from:\S+@\S+ ".+"$/.test(b.q || '')) problems.push(`搜索词应该是「from:<发件人> "<标题>"」，实际是 ${JSON.stringify(b.q)}`);
    if (!gmailApp && b.q != null) problems.push('不该带 data-mail-q');
    if (merged ? !(official(want) && official(b.href) && b.href.startsWith(ios ? 'googlechromes://' : 'https://')) : b.href !== want)
      problems.push(`地址应该是 ${want}${merged ? '（或别的来源的官网地址）' : ''}，实际是 ${b.href}`);
    const offs = btns.filter(x => official(x.href) && x.q == null);
    if (offs.length > 1) problems.push(`有 ${offs.length} 个去官网的按钮（应该只有一个）：${offs.map(x => x.href).join('、')}`);
    if (b.label !== c.label) problems.push(`按钮文字应该是「${c.label}」，实际是「${b.label}」`);
    if (!ios && b.target !== '_blank') problems.push('电脑上应该在新标签页打开');
    if (c.post.source === 'seek' && /\/apply\b/.test(b.href)) problems.push('SEEK 不能链接 /apply（SEEK App 不接管投递页）');
    if (problems.length) fail(`${dev} ${c.name} #${c.id}：${problems.join('；')}`); else ok(`${c.name}  ${b.href.slice(0, 60)}`);
  }
  // ── 4. 复制 JD：复制的是完整原文（不是折叠后看到的那段）；第二个来源的按钮在 <summary> 里，点了不展开 ──
  {
    const multi = jobs.find(j => (j.sources || '').includes(','));
    const ids = [multi?.id, ...jobs.slice(0, 30).map(j => j.id)].filter(Boolean);
    let detail = null;
    for (const id of ids) {
      const d = await (await fetch(`${BASE}/api/jobs/${id}`)).json();
      if (d.postings[0]?.description) { detail = d; if (d.postings.slice(1).some(p => p.description)) break; }
    }
    if (!detail) console.log('  - 找不到有 JD 的职位，跳过「复制 JD」');
    else {
      const context = await browser.newContext({ ...devices[dev], serviceWorkers: 'block' });
      await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: BASE });
      const p = await context.newPage();
      p.on('pageerror', e => pageErrors.push(e.message));
      await p.route('**/*', r => r.request().method() === 'GET' ? r.continue() : r.abort());
      try {
        await p.goto(`${BASE}/?job=${detail.job.id}`);
        await p.locator('[data-act="jd-copy"][data-i="0"]').click({ timeout: 10000 });
        await p.waitForTimeout(200);
        if (await p.evaluate(() => navigator.clipboard.readText()) !== detail.postings[0].description) throw new Error('复制的不是第一个来源的完整 JD');
        const i = detail.postings.findIndex((x, k) => k > 0 && x.description);
        if (i > 0) {
          const btn = p.locator(`[data-act="jd-copy"][data-i="${i}"]`);
          await btn.scrollIntoViewIfNeeded();
          await btn.click({ timeout: 5000 });
          await p.waitForTimeout(200);
          if (await p.evaluate(() => navigator.clipboard.readText()) !== detail.postings[i].description) throw new Error(`复制的不是第 ${i + 1} 个来源的 JD`);
          if (await btn.evaluate(b => b.closest('details').open)) throw new Error('点 <summary> 里的复制按钮把 JD 展开了');
        }
        ok(`复制 JD（#${detail.job.id}，${i > 0 ? '含第二个来源' : '只有一个来源'}）`);
      } catch (e) { fail(`${dev} 复制 JD：${e.message.split('\n')[0]}`); }
      finally { await context.close(); }
    }
  }
  // ── 5. 找人内推：三个 LinkedIn 人员搜索链接 + 每个学校 / 以前的公司一个（大厂排在投递按钮前面；公司名去掉 Pty Ltd 等后缀、澳大利亚、第一个只要二度人脉）；全是中介帖时有提示 ──
  {
    const pick = async pred => { for (const j of jobs.slice(0, 200)) { const d = await (await fetch(`${BASE}/api/jobs/${j.id}`)).json(); if (pred(d)) return d; } };
    const samples = [['普通职位', await pick(d => d.job.company && !d.job.big && d.postings.some(p => !p.is_agency))],
                     ['中介帖', await pick(d => d.job.company && d.postings.length && d.postings.every(p => p.is_agency))],
                     ['大厂', await pick(d => d.job.big && d.postings.some(p => !p.is_agency))]];
    const NAMES = [['Accenture Australia', 'Accenture'], ['Canva Pty Ltd', 'Canva'], ['Gallagher Group', 'Gallagher'], ['NCS Group Australia', 'NCS'],
                   ['Telstra Group Limited', 'Telstra'], ['Commonwealth Bank of Australia', 'Commonwealth Bank of Australia'],
                   ['Microsoft (Australia)', 'Microsoft'], ['Australia', 'Australia'], ['Salt', 'Salt'], ['Deloitte Australia & New Zealand', 'Deloitte']];
    if (await page.evaluate(() => typeof companyName === 'function')) {
      const bad = [];
      for (const [raw, want] of NAMES) { const got = await page.evaluate(c => companyName(c), raw); if (got !== want) bad.push(`「${raw}」→「${got}」，应该是「${want}」`); }
      if (bad.length) fail(`${dev} 公司名清理：${bad.join('；')}`); else ok(`公司名清理（${NAMES.length} 种写法）`);
    } else fail(`${dev} 页面里没有 companyName`);
    for (const [name, d] of samples) {
      if (!d) { console.log(`  - 找人内推：库里没有「${name}」，跳过`); continue; }
      await page.goto(`${BASE}/?job=${d.job.id}`);
      await page.waitForSelector('[data-ref]', { timeout: 10000 }).catch(() => {});
      const links = await page.$$eval('[data-ref]', a => a.map(x => ({ href: x.getAttribute('href'), target: x.getAttribute('target') })));
      const note = await page.evaluate(() => document.querySelector('#dBody').innerText.includes('这是中介发的帖子'));
      const company = await page.evaluate(c => companyName(c), d.job.company);
      const problems = [];
      const extra = await page.evaluate(() => { const m = refProfile(); return m.schools.length + m.past.length; });   // 校友 / 前同事
      if (links.length !== 3 + extra) problems.push(`应该有 ${3 + extra} 个链接，实际 ${links.length} 个`);
      links.forEach((l, i) => {
        const u = new URL(l.href);
        if (u.origin + u.pathname !== 'https://www.linkedin.com/search/results/people/') problems.push(`第 ${i + 1} 个不是 LinkedIn 人员搜索：${l.href}`);
        if (!u.searchParams.get('keywords')?.startsWith(`"${company}"`)) problems.push(`第 ${i + 1} 个关键词不是公司名「${company}」`);
        if (u.searchParams.get('geoUrn') !== '["101452733"]') problems.push(`第 ${i + 1} 个没限定澳大利亚`);
        if ((u.searchParams.get('network') === '["S"]') !== (i === 0)) problems.push(`只有第 1 个应该限定二度人脉（第 ${i + 1} 个不对）`);
        if (!ios && l.target !== '_blank') problems.push('电脑上应该在新标签页打开');
      });
      // 大厂：「先找内推」在投递按钮前面；别的公司在后面
      const order = await page.evaluate(() => {
        const secs = [...document.querySelectorAll('#dBody .sec h3')], ref = secs.find(h => h.textContent.includes('找内推'));
        const apply = document.querySelector('#dBody .links a.link-btn:not([data-ref])');
        return { big: !!(ref && ref.textContent.includes('大厂')), before: !!(ref && apply && (ref.compareDocumentPosition(apply) & Node.DOCUMENT_POSITION_FOLLOWING)) };
      });
      if (order.big !== !!d.job.big) problems.push(`大厂标记不对（接口 ${!!d.job.big}，页面 ${order.big}）`);
      if (order.before !== !!d.job.big) problems.push(d.job.big ? '大厂的找内推应该在投递按钮前面' : '不是大厂，找内推应该在投递按钮后面');
      if (note !== (name === '中介帖')) problems.push(note ? '不是中介帖却显示了中介提示' : '中介帖没有提示');
      if (problems.length) fail(`${dev} 找人内推 ${name} #${d.job.id}：${problems.join('；')}`); else ok(`找人内推 ${name} #${d.job.id}（${company}）`);
    }
  }
  // ── 6. 相关邮件：电脑上开网页版那一封；iPhone 上点了把「from:<发件人> "<标题>"」复制到剪贴板，再去 googlegmail:// ──
  {
    let d = null;
    for (const j of jobs.filter(j => j.status !== 'new').slice(0, 100)) {
      const x = await (await fetch(`${BASE}/api/jobs/${j.id}`)).json();
      if (x.emails?.some(m => m.from_addr && m.subject)) { d = x; break; }
    }
    if (!d) console.log('  - 找不到有相关邮件的职位，跳过「打开邮件」');
    else {
      const m = d.emails[0];
      const context = await browser.newContext({ ...devices[dev], serviceWorkers: 'block' });
      await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: BASE });
      const p = await context.newPage();
      p.on('pageerror', e => pageErrors.push(e.message));
      await p.route('**/*', r => r.request().method() === 'GET' ? r.continue() : r.abort());
      try {
        await p.goto(`${BASE}/?job=${d.job.id}`);
        const a = p.locator('a.mail').first();
        await a.waitFor({ timeout: 10000 });
        const href = await a.getAttribute('href'), target = await a.getAttribute('target');
        if (!ios) {
          const want = `https://mail.google.com/mail/u/0/#all/${m.thread_id}`;
          if (href !== want || target !== '_blank') throw new Error(`应该在新标签页打开 ${want}，实际 ${href} target=${target}`);
        } else {
          if (href !== 'googlegmail://') throw new Error(`地址应该是 googlegmail://，实际 ${href}`);
          await p.evaluate(() => navigator.clipboard.writeText(''));
          await a.scrollIntoViewIfNeeded();
          await a.click();
          await p.waitForTimeout(300);
          const want = `from:${m.from_addr} "${m.subject.replace(/"/g, ' ').replace(/\s+/g, ' ').trim()}"`;
          const got = await p.evaluate(() => navigator.clipboard.readText());
          if (got !== want) throw new Error(`剪贴板应该是 ${JSON.stringify(want)}，实际 ${JSON.stringify(got)}`);
        }
        ok(`打开邮件 #${d.job.id}  ${ios ? '复制搜索词 + googlegmail://' : href.slice(0, 60)}`);
      } catch (e) { fail(`${dev} 打开邮件：${e.message.split('\n')[0]}`); }
      finally { await context.close(); }
    }
  }
  // ── 7. 官网公司名单 ──
  {
    const d = await (await fetch(BASE + '/api/ats')).json();
    try {
      await page.goto(BASE + '/');
      // 等页面启动完（列表画出来）再点菜单：太早点的话菜单打不开（2026-12-11 偶发超时）
      await page.waitForFunction(() => document.querySelector('#list')?.children.length > 0, null, { timeout: 15000 });
      await page.click('#menuBtn');
      // 等弹层滑到位再点：还在滑的时候按钮在屏幕外，Playwright 会先把它滚进来，这一滚就是「下滑关闭」，弹层关掉（2026-12-11 偶发超时）
      await page.waitForFunction(() => {
        const el = document.querySelector('[data-act="ats"]'); if (!el) return false;
        const y = el.getBoundingClientRect().y, same = y === window.__atsY; window.__atsY = y;
        return same && y >= 0 && y < innerHeight;
      }, null, { timeout: 10000, polling: 150 });
      await page.click('[data-act="ats"]', { timeout: 10000 });
      await page.waitForSelector('[data-ats-toggle]', { timeout: 10000, state: 'attached' }).catch(() => {});
      const n = await page.$$eval('[data-ats-toggle]', x => x.length);
      if (n !== d.boards.length) throw new Error(`名单应该有 ${d.boards.length} 家，页面上 ${n} 家`);
      ok(`官网公司名单 ${n} 家`);
    } catch (e) { fail(`${dev} 官网公司名单：${e.message.split('\n')[0]}`); }
  }
  if (pageErrors.length) fail(`${dev} 脚本报错：${pageErrors.join(' | ')}`);
}
await browser.close();
if (errors.length) { console.log(`\nui_check：${errors.length} 处不对`); process.exit(1); }
console.log('\nui_check：通过');
