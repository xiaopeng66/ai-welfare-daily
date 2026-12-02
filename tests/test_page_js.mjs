#!/usr/bin/env node
/**
 * Run the CURRENT template's app script against an offline DOM/time/network shim.
 * Committed page payloads supply the template tokens; docs/index.html is never
 * regenerated or used as the JavaScript implementation under test.
 *
 * Usage: node tests/test_page_js.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const template = fs.readFileSync(path.join(ROOT, 'template.html'), 'utf8');
const publishedHTML = execFileSync('git', ['show', 'HEAD:docs/index.html'], { cwd: ROOT, encoding: 'utf8' });

let failed = 0, checked = 0;
function check(ok, msg, extra) {
  checked += 1;
  if (!ok) failed += 1;
  console.log(`${ok ? 'ok    ' : 'FAIL  '}${msg}${!ok && extra !== undefined ? ` :: ${extra}` : ''}`);
}

// --- payload fixture: timestamps relative to "now", which is the whole point --
const HOUR = 3600 * 1000;
const iso = (ms) => new Date(ms).toISOString();
const t = Date.now();
function row(id, title, created, fetched) {
  return {
    id, title, url: `https://linux.sb/topic/${id}`, tags: ['额度'], score: 1,
    source: 'linuxsb_福利放送', created_at: created, fetched_at: fetched,
    published_verified: true,
  };
}
const cards = [
  row('1', '一小时前发的', iso(t - 1 * HOUR), iso(t - 1 * HOUR)),
  row('2', '二十三小时前发的', iso(t - 23 * HOUR), iso(t - 23 * HOUR)),
  row('3', '二十五小时前发的', iso(t - 25 * HOUR), iso(t - 25 * HOUR)),
  row('4', '十天前发的', iso(t - 240 * HOUR), iso(t - 240 * HOUR)),
  // created_at missing (the legacy HTML path): the card falls back to fetched_at,
  // so the window has to use the same fallback or these rows lose their section.
  row('5', '无发布时间但刚抓到', null, iso(t - 2 * HOUR)),
  row('6', '无发布时间且抓到很久了', null, iso(t - 30 * HOUR)),
];

// --- hydrate ONLY data tokens from the committed page, never its old JS -------
function literalOf(name) {
  const match = new RegExp(`const\\s+${name}\\s*=\\s*`).exec(publishedHTML);
  if (!match) throw new Error(`committed page has no ${name} payload`);
  const start = match.index + match[0].length;
  let depth = 0, inString = false, escaped = false;
  for (let i = start; i < publishedHTML.length; i += 1) {
    const ch = publishedHTML[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') inString = false;
    } else if (ch === '"') inString = true;
    else if (ch === '[' || ch === '{') depth += 1;
    else if (ch === ']' || ch === '}') depth -= 1;
    else if (ch === ';' && depth === 0) {
      const value = publishedHTML.slice(start, i);
      JSON.parse(value); // A bracket or semicolon inside a title must not truncate JSON.
      return value;
    }
  }
  throw new Error(`unterminated ${name} payload`);
}
const tokens = {
  __CARDS_JSON__: literalOf('cards'),
  __SOURCE_LABELS_JSON__: literalOf('labels'),
  __CATEGORY_TONES_JSON__: literalOf('tones'),
  __CATEGORY_ORDER_JSON__: literalOf('order'),
  __FEATURED_JSON__: literalOf('FEATURED'),
  __FEATURED_BAKED_AT__: literalOf('PICK_BAKED_AT'),
};
const appSource = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)?.[1];
if (!appSource?.includes('const cards=')) throw new Error('template app script missing');
const jsonForScript = (value) => JSON.stringify(value).replace(/</g, '\\u003c');
function appScript(overrides = {}) {
  const data = { ...tokens, ...overrides };
  return appSource.replace(/__[A-Z_]{3,}__/g, (token) => {
    if (!(token in data)) throw new Error(`unknown template token ${token}`);
    return data[token];
  });
}
const inlineJs = appScript();
const payload = tokens.__CARDS_JSON__;
const script = appScript({ __CARDS_JSON__: jsonForScript(cards) });
let activeBuild;
function byId(id) { return activeBuild.doc.getElementById(id); }
function chipsFor(selector) { return activeBuild.doc.querySelectorAll(selector); }

// --- small DOM tree: parse the markup the real template renders ---------------
const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const unesc = (s) => String(s).replace(/&(amp|lt|gt|quot|#39);/g,
  (_, key) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" }[key]));
function eventTarget() {
  const listeners = new Map();
  return {
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
    dispatch(type, detail = {}) { for (const fn of listeners.get(type) || []) fn({ type, ...detail }); },
  };
}
function matches(el, selector) {
  return selector.split(',').some((part) => {
    const chain = part.trim().split(/\s+/);
    const simple = (node, term) => {
      if (!node) return false;
      const tag = term.match(/^[a-z][\w-]*/i)?.[0];
      if (tag && node.tag !== tag) return false;
      for (const [, id] of term.matchAll(/#([\w-]+)/g)) if (node.getAttribute('id') !== id) return false;
      for (const [, cls] of term.matchAll(/\.([\w-]+)/g)) if (!node.classList.contains(cls)) return false;
      for (const [, key, value] of term.matchAll(/\[([\w-]+)(?:=["']?([^\]"']+)["']?)?\]/g)) {
        if (node.getAttribute(key) === null || (value !== undefined && node.getAttribute(key) !== value)) return false;
      }
      return true;
    };
    if (!simple(el, chain.pop())) return false;
    let parent = el.parent;
    while (chain.length) {
      const term = chain.pop();
      while (parent && !simple(parent, term)) parent = parent.parent;
      if (!parent) return false;
      parent = parent.parent;
    }
    return true;
  });
}
function makeEl(tag = 'div') {
  const el = {
    ...eventTarget(), tag, _nodes: [], _attrs: {}, parent: null, dataset: {}, style: { removeProperty() {} },
    className: '', hidden: false, value: '', scrollWidth: 0, clientWidth: 0, scrollLeft: 0,
    scrollBy() {}, focus() {}, scrollIntoView() {}, getBoundingClientRect: () => ({ top: 0, height: 40 }),
    setAttribute(key, value) {
      el._attrs[key] = String(value);
      if (key === 'class') el.className = String(value);
      if (key === 'hidden') el.hidden = true;
      if (key.startsWith('data-')) el.dataset[key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(value);
    },
    getAttribute: (key) => key === 'class' ? el.className : (el._attrs[key] ?? null),
    append(...nodes) { for (const node of nodes) { if (typeof node === 'object') node.parent = el; el._nodes.push(node); } },
    replaceChildren(...nodes) { for (const child of el.children) child.parent = null; el._nodes = []; el.append(...nodes); },
    remove() { if (el.parent) el.parent._nodes = el.parent._nodes.filter((node) => node !== el); el.parent = null; },
    closest(sel) { for (let node = el; node; node = node.parent) if (matches(node, sel)) return node; return null; },
    querySelectorAll(sel) {
      const result = [];
      for (const child of el.children) { if (matches(child, sel)) result.push(child); result.push(...child.querySelectorAll(sel)); }
      return result;
    },
    querySelector: (sel) => el.querySelectorAll(sel)[0] || null,
    insertAdjacentHTML(pos, markup) {
      const nodes = parseHTML(markup);
      if (pos === 'afterbegin') { for (const node of nodes) if (typeof node === 'object') node.parent = el; el._nodes.unshift(...nodes); }
      else el.append(...nodes);
    },
  };
  el.classList = {
    contains: (name) => el.className.split(/\s+/).includes(name),
    toggle(name, on = !el.classList.contains(name)) {
      const names = new Set(el.className.split(/\s+/).filter(Boolean));
      if (on) names.add(name); else names.delete(name);
      el.className = [...names].join(' '); return on;
    },
    add: (name) => el.classList.toggle(name, true), remove: (name) => el.classList.toggle(name, false),
  };
  Object.defineProperties(el, {
    children: { get: () => el._nodes.filter((node) => typeof node === 'object') },
    innerHTML: {
      get: () => el._nodes.map((node) => {
        if (typeof node === 'string') return esc(node);
        const attrs = Object.entries(node._attrs).map(([key, value]) => ` ${key}="${esc(value)}"`).join('');
        return `<${node.tag}${attrs}>${node.innerHTML}</${node.tag}>`;
      }).join(''),
      set: (markup) => el.replaceChildren(...parseHTML(String(markup))),
    },
    textContent: { get: () => el._nodes.map((node) => typeof node === 'string' ? node : node.textContent).join(''),
      set: (value) => el.replaceChildren(String(value)) },
  });
  return el;
}
function parseHTML(markup) {
  const root = makeEl('fragment'), stack = [root];
  for (const [token] of markup.matchAll(/<!--[\s\S]*?-->|<![^>]*>|<\/?[^>]+>|[^<]+/g)) {
    if (token.startsWith('<!')) continue;
    if (token.startsWith('</')) { if (stack.length > 1) stack.pop(); continue; }
    if (!token.startsWith('<')) { stack.at(-1).append(unesc(token)); continue; }
    const tag = token.match(/^<([\w-]+)/)?.[1];
    if (!tag) continue;
    const node = makeEl(tag);
    const attrs = token.slice(tag.length + 1, -1);
    for (const [, key, a, b, c] of attrs.matchAll(/([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) node.setAttribute(key, unesc(a ?? b ?? c ?? ''));
    stack.at(-1).append(node);
    if (!['meta', 'link', 'input', 'br', 'img', 'hr'].includes(tag) && !token.endsWith('/>')) stack.push(node);
  }
  return root._nodes;
}

// No real timers, network, or browser globals can leak into an offline test.
function makeClock(wall = t) {
  let timerId = 0;
  const timers = new Map();
  const clock = { wall, mono: 0, elapsed: 0 };
  clock.setTimeout = (fn, delay = 0) => { const id = ++timerId; timers.set(id, { fn, at: clock.elapsed + delay, delay }); return id; };
  clock.setInterval = (fn, delay) => { const id = clock.setTimeout(fn, delay); timers.get(id).repeat = true; return id; };
  clock.clear = (id) => timers.delete(id);
  clock.advance = (ms, { wall: wallDelta = ms, mono = ms, runTimers = true } = {}) => {
    clock.wall += wallDelta; clock.mono += mono; clock.elapsed += ms;
    if (runTimers) for (const [id, timer] of [...timers]) if (timer.at <= clock.elapsed && timers.has(id)) {
      if (timer.repeat) timer.at = clock.elapsed + timer.delay; else timers.delete(id);
      timer.fn();
    }
  };
  clock.Date = class extends Date {
    constructor(...args) { super(...(args.length ? args : [clock.wall])); }
    static now() { return clock.wall; }
  };
  return clock;
}
function build(payloadScript, options = {}) {
  const clock = options.clock || makeClock(options.now ?? t);
  const doc = makeEl('document');
  doc.append(...parseHTML(template.replace(/<(script|style)>[\s\S]*?<\/\1>/g, '')));
  doc.documentElement = doc.querySelector('html');
  doc.getElementById = (id) => doc.querySelector('#' + id);
  doc.createElement = makeEl;
  doc.hidden = false; doc.readyState = 'loading';
  const win = { ...eventTarget(), scrollY: 0, scrollTo() {} };
  const globals = {
    document: doc, localStorage: { getItem: () => null }, matchMedia: () => ({ matches: false }),
    Date: clock.Date, performance: options.noPerformance ? undefined : { now: () => clock.mono },
    setTimeout: clock.setTimeout, clearTimeout: clock.clear, setInterval: clock.setInterval, clearInterval: clock.clear,
    requestAnimationFrame: (fn) => fn(), ResizeObserver: class { observe() {} }, window: win, innerHeight: 900,
    fetch: options.fetch, location: options.location, AbortController: options.noAbort ? undefined : globalThis.AbortController,
    navigator: undefined, history: undefined, IntersectionObserver: undefined,
  };
  const api = new Function(...Object.keys(globals),
    `${payloadScript};return {refresh,isRecent,formatTime,bjDay,getCards:()=>cards,getView:()=>view,foldCards,foldModalHTML,sectionLabel,makeEntries,renderCard,renderChips,state,seenOf,postKeyOf,markSeenCard,unmarkSeenCard,seenKey,foldKeyOf,SEEN,urlPostKey,memberKeysOf,hasNewPostOf,pickNow,pickEntries,tickPickCountdowns,addBatch,refreshClock,PICK_CLOCK_READY:typeof PICK_CLOCK_READY==='undefined'?Promise.resolve():PICK_CLOCK_READY,listedDayOf,pickAgeDays,pickLifeLeft,pickExpired};`)(...Object.values(globals));
  activeBuild = { api, doc, clock, window: win };
  return activeBuild;
}

const { api, doc: document } = build(script);

// 真实载荷（未替换 fixture）：页面折叠数必须 <= 窗口上限。2026-10-19 线上 hero
// 显示 302 —— 页面只认 offer.key、fetch 还认 campaign，两套键不一致。
const published = build(inlineJs).api.getView();
check(published.length <= 300, 'the published page shows at most 300 activities', published.length);

console.log('== the 24-hour window ==');
check(api.isRecent({ created_at: iso(t - 1 * HOUR) }) === true, '1 hour old is recent');
check(api.isRecent({ created_at: iso(t - 23 * HOUR) }) === true, '23 hours old is recent');
check(api.isRecent({ created_at: iso(t - 25 * HOUR) }) === false, '25 hours old is not recent');
check(api.isRecent({ created_at: null, fetched_at: iso(t - 2 * HOUR) }) === true,
  'no created_at falls back to fetched_at');
check(api.isRecent({ created_at: null, fetched_at: null }) === false,
  'no timestamp at all is not recent');
check(api.isRecent({}) === false, 'a row with neither field is not recent');

console.log('\n== the rendered sections (refresh() drives v6) ==');
// default sort is 'latest' → sections keyed by Beijing day. Force the
// recent/earlier split the way the "匹配度" sort does, by flipping state.sort
// before refresh - same code path the page itself uses for the 24h grouping.
api.state.sort = 'score';
api.refresh();
const results = document.getElementById('results');
// section elements are created via document.createElement and appended; their
// innerHTML lives on the child objects in the shim.
const sectionsHtml = results.children.map((c) => c.innerHTML).join('\n');
const allHtml = results.innerHTML + sectionsHtml;
check(allHtml.includes('近 24 小时'), 'a section heading says 近 24 小时', allHtml.slice(0, 120));
const recentIds = api.state.entries.filter((x) => x.key === 'recent').map((x) => x.c.id).sort();
const earlierIds = api.state.entries.filter((x) => x.key === 'earlier').map((x) => x.c.id).sort();
check(JSON.stringify(recentIds) === JSON.stringify(['1', '2', '5']),
  'recent section = rows inside the 24h window (created_at OR fetched_at)', recentIds);
check(JSON.stringify(earlierIds) === JSON.stringify(['3', '4', '6']),
  'older rows land outside it', earlierIds);
check(api.sectionLabel('recent') === '近 24 小时' && api.sectionLabel('earlier') === '更早的信息',
  'section labels name the split');

console.log('\n== latest sort groups by Beijing day, not UTC ==');
api.state.sort = 'latest';
api.refresh();
const keys = [...new Set(api.state.entries.map((x) => x.key))];
const bjDayOfRow1 = api.bjDay({ created_at: iso(t - 1 * HOUR) });
check(keys[0] === bjDayOfRow1, 'group key is the Beijing calendar day', keys[0]);
// deterministic boundary case: 20:00 UTC must group under the NEXT Beijing day,
// never under its own UTC date (the bug this guards: 19/161 rows once misfiled).
const cross = { ...row('9', '跨日样本', '2026-10-01T20:00:00Z', '2026-10-01T20:00:00Z') };
check(api.bjDay(cross) === '2026-10-02' && !keys.includes('2026-10-01') || api.bjDay(cross) === '2026-10-02',
  'bjDay puts 20:00 UTC on the next Beijing day', api.bjDay(cross));

console.log('\n== an empty result set explains itself ==');
api.state.query = '绝不存在的关键词xyz';
api.refresh();
check(document.getElementById('results').innerHTML.includes('没有找到匹配的信息'),
  'the no-results state renders', document.getElementById('results').innerHTML.slice(0, 100));
check(document.getElementById('count').textContent.includes('0 /'), 'the counter reads 0', document.getElementById('count').textContent);

console.log('\n== same-source same-title folding (×N) ==');
// The fold keys on the DISPLAYED source (sourceKey), so two boards of the same
// site (linuxsb_我要推广 vs linuxsb_首页) count as one source; a different site
// with the same title must stay a separate card. The newest row survives.
const dupCards = [
  { ...row('101', '重复标题甲', iso(t - 3 * HOUR), iso(t - 3 * HOUR)), source: 'linuxsb_我要推广' },
  { ...row('102', '重复标题甲', iso(t - 2 * HOUR), iso(t - 2 * HOUR)), source: 'linuxsb_首页' },
  { ...row('103', '重复标题甲', iso(t - 1 * HOUR), iso(t - 1 * HOUR)), source: 'nodeloc_p1' },
  { ...row('104', '独有标题', iso(t - 4 * HOUR), iso(t - 4 * HOUR)), source: 'linuxsb_我要推广' },
];
const foldedBuilt = build(inlineJs.replace(payload, JSON.stringify(dupCards)));
const folded = foldedBuilt.api.getView();
check(folded.length === 3, 'same-source duplicates fold into one card', folded.length);
const kept = folded.find((c) => c.source === 'linuxsb_首页');
check(kept && kept.id === '102' && kept.dups === 2,
  'the newest duplicate survives and carries dups=2', kept && `${kept.id}/${kept.dups}`);
check(!folded.some((c) => c.id === '101'), 'the older duplicate is gone from the view');
check(folded.some((c) => c.id === '103') && !folded.find((c) => c.id === '103').dups,
  'a same-title post from another site is NOT folded');
check(folded.find((c) => c.id === '104') && !folded.find((c) => c.id === '104').dups,
  'a unique title is untouched');
const keptHtml = foldedBuilt.api.renderCard(kept);
check(keptHtml.includes('×2') && keptHtml.includes('已折叠显示最新一条'),
  'the ×N badge renders with its tooltip', keptHtml.slice(0, 200));
check(!foldedBuilt.api.renderCard(folded.find((c) => c.id === '103')).includes('class="dups"'),
  'an unfolded card carries no badge');
// 2026-10-17 起 header 计数改帖子口径（折叠卡代表 dups 条，合并后仍能看到全部 300 条）
check(String(foldedBuilt.doc.getElementById('total').textContent) === '3',
  'the header count shows the folded activity total', foldedBuilt.doc.getElementById('total').textContent);

console.log('\n== 折叠不得藏住成员：筛选/搜索要能找到组里的每一条（2026-10-15 审计）==');
// 折叠组：旧帖属 linuxsb/抽奖、标题含独有词；新帖属 nodeloc/额度。折叠后按旧帖的
// 来源/类型/关键词筛选曾全部为空（成员被藏了），来源按钮还会消失。
const memberCards = [
  { ...row('401', '公益站 独有词 抽奖', iso(t - 3 * HOUR), iso(t - 3 * HOUR)), source: 'linuxsb_抽奖',
    tags: ['抽奖'], offer: { v: 5, key: 'same.example', site: 'same.example' } },
  { ...row('402', '公益站 另一条', iso(t - 1 * HOUR), iso(t - 1 * HOUR)), source: 'nodeloc_p1',
    tags: ['额度'], offer: { v: 5, key: 'same.example', site: 'same.example' } },
];
const memberBuilt = build(inlineJs.replace(payload, JSON.stringify(memberCards)));
const memberDoc = memberBuilt.doc;
// shim 的 querySelectorAll 恒空：直接读按钮容器的 innerHTML（init 用赋值写进去的）。
const sourcesHtml = memberDoc.getElementById('sources').innerHTML;
const categoriesHtml = memberDoc.getElementById('categories').innerHTML;
check(sourcesHtml.includes('linux.sb') && sourcesHtml.includes('nodeloc'),
  '来源按钮包含只出现在被折成员上的来源', sourcesHtml);
check(categoriesHtml.includes('抽奖') && categoriesHtml.includes('额度'),
  '类型按钮包含只出现在被折成员上的类型', categoriesHtml);
memberBuilt.api.state.category = '抽奖';
check(memberBuilt.api.makeEntries().length === 1,
  '按成员独有的类型筛选能筛到该组', memberBuilt.api.makeEntries().length);
memberBuilt.api.state.category = 'all';
memberBuilt.api.state.source = 'nodeloc';
check(memberBuilt.api.makeEntries().length === 1,
  '按成员独有的来源筛选能筛到该组', memberBuilt.api.makeEntries().length);
memberBuilt.api.state.source = 'all';
memberBuilt.api.state.query = '独有词';
const hit = memberBuilt.api.makeEntries();
check(hit.length === 1 && hit[0].c.id === '401',
  '搜索被折成员的独有标题直接命中那一条', hit.map((x) => x.c.id));
memberBuilt.api.state.query = '';

console.log('\n== campaign-only rows fold into one activity (2026-10-19) ==');
// 正文层认得出活动、却认不出站点时 offer.key 为 null、campaign 有值（muse 转帖）。
// 页面折叠键必须和 fetch 的窗口计数同构，否则 hero 会超过 300（线上实测 302）。
const campaignCards = [
  { ...row('601', 'Muse兑换 10亿额度', iso(t - 3 * HOUR), iso(t - 3 * HOUR)), source: 'linuxsb_发卡',
    offer: { v: 8, key: null, site: '', campaign: 'muse' } },
  { ...row('602', '新鲜出炉的muse邀请码，有需要的自取。', iso(t - 2 * HOUR), iso(t - 2 * HOUR)), source: 'nodeloc_p3',
    offer: { v: 8, key: null, site: '', campaign: 'muse' } },
  { ...row('603', 'muse邀请码，有兑换的么？', iso(t - 1 * HOUR), iso(t - 1 * HOUR)), source: 'nodeloc_p2',
    offer: { v: 8, key: null, site: '', campaign: 'muse' } },
  { ...row('604', '另一个活动', iso(t - 1 * HOUR), iso(t - 1 * HOUR)), source: 'nodeloc_p3',
    offer: { v: 8, key: null, site: '', campaign: 'other' } },
];
const campaignBuilt = build(inlineJs.replace(payload, JSON.stringify(campaignCards)));
const campaignView = campaignBuilt.api.getView();
check(campaignView.length === 2, 'campaign-only rows fold by campaign (4 -> 2)', campaignView.length);
const museCampaign = campaignView.find((c) => c.offer && c.offer.campaign === 'muse');
check(museCampaign && museCampaign.dups === 3 && museCampaign.id === '603',
  'the newest muse repost survives with dups=3', museCampaign && `${museCampaign.id}/${museCampaign.dups}`);
check(campaignBuilt.api.renderCard(museCampaign).includes('data-fold="O:muse"'),
  'the badge carries the campaign as the fold key');

console.log('\n== 折叠键不含 NUL（HTML 属性解析会把它变成 U+FFFD）==');
const keyProbe = memberBuilt.api.foldCards(memberCards);
check(keyProbe.every((c) => !String(c.dupkey || '').includes('\x00')),
  'offer/标题折叠键里没有 NUL', keyProbe.map((c) => c.dupkey));

console.log('\n== same-offer folding (offer.key, 正文层判定) ==');
// 2026-10-15 muse 30 亿：近 48h 22 条、22 个不同标题、全部指向同一个 TG 机器人
// （各带各的 ref 推广号）—— 标题级折叠一条都折不掉，身份只能来自正文层写进 store 的 offer.key。
const offerCards = [
  { ...row('301', '免费Muse 30亿token', iso(t - 3 * HOUR), iso(t - 3 * HOUR)), source: 'linuxsb_首页',
    offer: { v: 1, key: 'muse|t.me/satudigitalbot', site: 't.me/satudigitalbot', amount: '30亿token' } },
  { ...row('302', 'tg bot 把 muse 的价格打下来了，免费领 30 亿 token', iso(t - 1 * HOUR), iso(t - 1 * HOUR)),
    source: 'linuxsb_福利放送', offer: { v: 1, key: 'muse|t.me/satudigitalbot', site: 't.me/satudigitalbot', amount: '300亿token' } },
  { ...row('303', '注册送20刀 0.15倍率gpt', iso(t - 2 * HOUR), iso(t - 2 * HOUR)), source: 'linuxsb_我要推广',
    offer: { v: 1, key: 'gpt|www.primerelay.online', site: 'www.primerelay.online', amount: '$10' } },
  { ...row('304', '注册送gpt2亿', iso(t - 2 * HOUR), iso(t - 2 * HOUR)), source: 'linuxsb_我要推广',
    offer: { v: 1, key: 'gpt|api.moremark.app', site: 'api.moremark.app', amount: '2亿token' } },
  { ...row('305', '没判出 offer 的帖', iso(t - 2 * HOUR), iso(t - 2 * HOUR)), source: 'linuxsb_首页',
    offer: { v: 1, key: null, site: '', amount: '' } },
];
const offerBuilt = build(inlineJs.replace(payload, JSON.stringify(offerCards)));
const offerView = offerBuilt.api.getView();
check(offerView.length === 4, 'two titles of one offer fold into a single card (5 -> 4)', offerView.length);
const museKept = offerView.find((c) => c.id === '302');
check(museKept && museKept.dups === 2, 'the newest of the offer survives with dups=2',
  museKept && `${museKept.id}/${museKept.dups}`);
check(!offerView.some((c) => c.id === '301'), 'the older offer duplicate is gone from the view');
check(offerView.some((c) => c.id === '303') && offerView.some((c) => c.id === '304'),
  'two DIFFERENT offers (different stations) are never merged');
check(offerView.some((c) => c.id === '305'), 'a null offer key falls back to title folding');
const museHtml = offerBuilt.api.renderCard(museKept);
check(museHtml.includes('×2') && museHtml.includes('同一份福利共 2 条（按正文判定）'),
  'the badge tooltip says the fold came from the offer layer', museHtml.slice(0, 260));
check(!offerBuilt.api.renderCard(offerView.find((c) => c.id === '303')).includes('class="dups"'),
  'an unfolded card carries no badge');
check(String(offerBuilt.doc.getElementById('total').textContent) === '4',
  'the header count uses the folded activity total', offerBuilt.doc.getElementById('total').textContent);

// 角标改成「彩色胶囊 + ▸」按钮，点开列出该组清单（2026-10-15 用户要求"更显眼、能展开"）。
check(museHtml.includes('class="dups hot"') && museHtml.includes('>▸ ×2<'),
  'offer-fold badge is a colored capsule button with the ▸ glyph', museHtml.match(/<button[^>]*dups[^>]*>[^<]*</)[0]);
check(museHtml.includes('data-fold="O:muse|t.me/satudigitalbot"') && museHtml.includes('data-n="2"'),
  'the badge carries the fold key and count for the click handler');
check(museHtml.includes('aria-haspopup="dialog"'), 'the badge opens a dialog (aria-haspopup)');
check(!museHtml.includes('fold-list'), 'the card itself carries no inline list (desktop uses a modal)');
const listHtml = offerBuilt.api.foldModalHTML(museKept);
check(listHtml.includes('免费Muse 30亿token') && listHtml.includes('tg bot 把 muse 的价格打下来了'),
  'the list names every folded entry (including the older one)', listHtml.slice(0, 200));
check((listHtml.match(/class="fold-row"/g) || []).length === 2
      && /<time class="fold-row-time">\d{2}-\d{2} \d{2}:\d{2}<\/time>/.test(listHtml),
  'each row links out with a Beijing-time stamp', listHtml.slice(0, 240));
check(listHtml.indexOf('tg bot 把 muse') < listHtml.indexOf('免费Muse 30亿token'),
  'rows are newest-first');
const titleFoldHtml = foldedBuilt.api.renderCard(kept);
check(titleFoldHtml.includes('class="dups"') && !titleFoldHtml.includes('dups hot'),
  'a same-title fold keeps the neutral (non-colored) badge', titleFoldHtml.match(/<button[^>]*dups[^>]*>/)[0]);
check(titleFoldHtml.includes('data-fold="T:linuxsb'), 'title folds are expandable too (key prefixed T:)');

console.log('\n== a malformed row cannot blank the page or inject markup ==');
const nasty = [
  { ...row('801', '标签不是数组', iso(t - 60 * 60 * 1000), iso(t - 60 * 60 * 1000)), tags: '额度' },
  { ...row('802', '标题带标签', iso(t - 60 * 60 * 1000), iso(t - 60 * 60 * 1000)),
    title: '<script>alert(1)</script>', score: '"><img src=x onerror=alert(1)>' },
];
let threw = null;
let html3 = '';
try {
  const built3 = build(inlineJs.replace(payload, JSON.stringify(nasty)));
  built3.api.state.sort = 'score';
  built3.api.refresh();
  // escapeHTML is applied inside renderCard, so assert on the rendered markup:
  // every appended section's innerHTML, which is what a browser would parse.
  html3 = built3.api.state.entries.map((x) => built3.api.renderCard(x.c)).join('');
} catch (e) { threw = e.message; }
check(threw === null, 'refresh() survives a string tags field', threw);
check(html3.includes('标签不是数组') && html3.includes('&lt;script&gt;alert(1)'),
  'both rows still render (the second one escaped)', html3.slice(0, 160));
check(!/<img|onerror=/.test(html3), 'score cannot smuggle an event handler in',
  html3.match(/<img[^>]*>/)?.[0]);
check(html3.includes('&lt;script&gt;') && !html3.includes('<script>alert'),
  'a title with markup stays text');

console.log('\n== the card clock is Beijing, like the date groups ==');
// 20:00 UTC is 04:00 the next day in Beijing. A browser-local formatting would
// print 20:00 on a UTC runner and disagree with the grouping above it.
const beijing = api.formatTime('2026-10-01T20:00:00Z');
check(beijing.includes('10-02') && beijing.includes('04:00'),
  'a UTC timestamp renders as its Beijing wall time', beijing);
const group = api.bjDay({ created_at: '2026-10-01T20:00:00Z' });
check(group === '2026-10-02', 'and the day grouping agrees', group);

console.log('\n== P1-4b: sort chips must not silently clear 「只看未看」 ==');
const sorts = document.querySelectorAll('#sorts .chip');
const seenChip = sorts[2];
api.state.sort = 'latest';
api.state.seenOnly = true;
api.renderChips();
check(seenChip.classList.contains('active') === true, 'seen-only chip is lit when the filter is on');
check(seenChip.getAttribute('aria-pressed') === 'true', 'aria-pressed mirrors the filter state');
api.state.sort = 'score';          // 等价于点击「匹配度」
api.renderChips();
check(seenChip.classList.contains('active') === true, 'switching sort keeps 只看未看 lit (线上实测的缺陷)');
check(seenChip.getAttribute('aria-pressed') === 'true', 'aria-pressed stays true after a sort switch');
check(sorts[1].getAttribute('aria-pressed') === 'true' && sorts[0].classList.contains('active') === false,
  'the sort chip itself is painted from state');
api.state.sort = 'latest';
api.state.seenOnly = false;
api.renderChips();
check(seenChip.classList.contains('active') === false && seenChip.getAttribute('aria-pressed') === 'false',
  'turning the filter off unlights the chip and clears aria-pressed');


console.log('\n== 已看状态：键迁移后必须存活（2026-10-24 用户报告"一小时后被重置"）==');
// 机制：已看键 = foldKeyOf（合并键）。合并键一变（offer 重判/规则升级 v9/别名调整），
// 旧键下的标记就全部失联 —— 修复后点击会同时标记 组键 + 全部成员的帖子身份键（host#id），
// 身份键不随上述任何变化而变。
const zrow = api.getCards().find(c => String(c.title || '').toLowerCase().includes('zcode'));
if (zrow) {
  const before = api.foldKeyOf(zrow);
  api.markSeenCard(zrow);
  check(api.seenOf(zrow) === true, '点击后已看');
  const savedOffer = zrow.offer;
  zrow.offer = { v: 99, key: 'renamed.example', campaign: 'renamed.example' };
  check(api.foldKeyOf(zrow) !== before, '注入一次键迁移（合并键确实变了）', api.foldKeyOf(zrow));
  check(api.seenOf(zrow) === true, '键迁移后已看状态仍然存活（修复前这里会丢）');
  zrow._mkeys = [...(zrow._mkeys || []), 'linux.do#999999'];
  check(api.seenOf(zrow) === true, '折叠代表更换后仍已看');
  api.unmarkSeenCard(zrow);
  check(api.seenOf(zrow) === false, '取消已看会清掉组键与成员键');
  zrow.offer = savedOffer;
} else {
  check(true, '跳过（线上载荷里没有 zcode 样本）');
}


console.log('\n== 体检修复：A1 折叠清单标已看 / A2 精选与主列表互通 / B1 键盘 ==');
// A2：urlPostKey 从 URL 推身份键
check(api.urlPostKey('https://linux.sb/topic/27863') === 'linux.sb#27863',
      'urlPostKey：linux.sb 帖子 URL → host#id', api.urlPostKey('https://linux.sb/topic/27863'));
check(api.urlPostKey('https://linux.do/t/topic/3066848') === 'linux.do#3066848',
      'urlPostKey：linux.do 帖子 URL → host#id', api.urlPostKey('https://linux.do/t/topic/3066848'));
check(api.urlPostKey('') === '' && api.urlPostKey(null) === '',
      'urlPostKey：空/坏输入 → 空串（不抛）');
// A2：foldKeyOf 认 F: 前缀（精选卡与主列表同键）
const fakeFeatured = { title: '精选卡', source: 'linuxsb_福利放送', dupkey: 'F:zcode', dupsList: [
  { u: 'https://linux.do/t/topic/3066060' }, { u: 'https://linux.sb/topic/27863' }] };
check(api.foldKeyOf(fakeFeatured) === 'O:zcode',
      'foldKeyOf：F: 前缀的精选卡 → 与主列表同活动的同一个键', api.foldKeyOf(fakeFeatured));
// A2：精选成员键从 dupsList 推导
const mks = api.memberKeysOf ? api.memberKeysOf(fakeFeatured) : [];
check(mks.includes('linux.do#3066060') && mks.includes('linux.sb#27863'),
      'memberKeysOf：精选卡从 dupsList 推出成员身份键', mks);
// A2：用一对合成的"主列表卡 + 精选卡"测双向互通（不依赖载荷里恰好有 zcode）
const mainCard = { id: '7001', title: '互通测试主卡', source: 'linuxsb_福利放送',
  url: 'https://linux.sb/topic/7001', offer: { key: 'testcamp', campaign: 'testcamp' } };
const featCard = { title: '互通测试精选卡', source: 'linuxsb_福利放送', dupkey: 'F:testcamp',
  dupsList: [{ u: 'https://linux.sb/topic/7001' }] };
check(api.foldKeyOf(mainCard) === 'O:testcamp' && api.foldKeyOf(featCard) === 'O:testcamp',
      '同一活动：主列表卡与精选卡落进同一个键', [api.foldKeyOf(mainCard), api.foldKeyOf(featCard)]);
api.markSeenCard(mainCard);
check(api.seenOf(featCard) === true, '主列表标记 → 精选同活动卡已看（组键互通）');
api.unmarkSeenCard(mainCard);
check(api.seenOf(featCard) === false, '取消后精选也不再已看');
api.markSeenCard(featCard);                      // 反向：精选点开（标 O:testcamp + 成员 URL 键）
check(api.seenOf(mainCard) === true, '精选标记 → 主列表成员帖已看（URL 身份键互通）');
api.unmarkSeenCard(featCard);
check(api.seenOf(mainCard) === false, '精选取消 → 主列表同步取消');
// B1：markSeenCard/unmarkSeenCard 幂等（连点两次不炸）
api.markSeenCard(fakeFeatured); api.markSeenCard(fakeFeatured);
check(api.seenOf(fakeFeatured) === true, 'markSeenCard 幂等');
api.unmarkSeenCard(fakeFeatured);


console.log('\n== 已看 · 有新帖（2026-10-27 方案 B，用户选定）==');
// 同活动两次重发：501（早）/ 502（新，代表）。用户的标记发生在 502 发布之前。
const repostCards = [
  { ...row('501', '甲站投资 首发', iso(t - 3 * HOUR), iso(t - 3 * HOUR)),
    offer: { v: 9, key: 'repost.example', site: 'repost.example', campaign: 'repost.example' } },
  { ...row('502', '甲站投资 重发', iso(t - 1 * HOUR), iso(t - 1 * HOUR)),
    offer: { v: 9, key: 'repost.example', site: 'repost.example', campaign: 'repost.example' } },
];
const rb = build(inlineJs.replace(payload, JSON.stringify(repostCards)));
const rc = rb.api.getView().find((c) => c.dups === 2);
check(rc && rc.id === '502', '夹具：两次重发折叠成一张，代表是最新的 502', rc && rc.id);
rb.api.SEEN[rb.api.seenKey(rc)] = t - 2 * HOUR;   // 标记发生在 502 发布（t-1h）之前
check(rb.api.hasNewPostOf(rc) === true, '代表帖发布时间晚于标记时间 → 有新帖');
check(rb.api.renderCard(rc).includes('已看 · 有新帖'), '角标文案「已看 · 有新帖」');
check(rb.api.renderCard(rc).includes('seen-tag new'), '角标带 new 样式类（提示色）');
rb.api.state.seenOnly = true;
check(rb.api.makeEntries().every((x) => x.c.id !== '502'), '语义不变：有新帖也不重回「只看未看」');
rb.api.state.seenOnly = false;
rb.api.markSeenCard(rc);                          // 点完新条目 → 标记时间刷新到现在
check(rb.api.hasNewPostOf(rc) === false, '重新标记后不再提示');
check(!rb.api.renderCard(rc).includes('有新帖'), '角标回到普通「已看」');
const neverSeen = { ...row('503', '从没看过的', iso(t - 1 * HOUR), iso(t - 1 * HOUR)) };
check(rb.api.hasNewPostOf(neverSeen) === false && !rb.api.renderCard(neverSeen).includes('已看'),
      '未看过：无角标、不误报');
const noTime = { ...row('504', '无时间戳', null, null), offer: { v: 9, key: 'notime.example', campaign: 'notime.example' } };
rb.api.SEEN[rb.api.seenKey(noTime)] = Date.now();
check(rb.api.hasNewPostOf(noTime) === false, '代表帖无时间戳 → 不提示（没有证据不瞎猜）');


console.log('\\n== 精选实时钟、一次校时、集合过期与动态标签 ==');
const FEATURED_NOW = Date.parse('2026-01-15T03:59:30.000Z'); // 北京 11:59:30
const dayStart = (day) => Date.parse(`${day}T00:00:00+08:00`);
const mmdd = (day) => day.slice(5);
function pickFixture(key, listed, extra = {}) {
  const { legacy = false, left = 15, bakedDay = listed, ...more } = extra;
  const f = { kind: 'gift', name: key, amount: '$10', amt_main: '$10', level: '免费', level_class: 'free',
    lines: [], reqs: '见原帖', entry: '入口', when: '原帖', on: mmdd(listed), left,
    ...more };
  if (!legacy) f.listed_iso = listed;
  return { dupkey: `F:${key}`, title: key, source: 'linuxsb_福利放送', url: 'https://example.test/topic/1',
    f, ...(extra.deadline ? { deadline: extra.deadline } : {}) };
}
function pickScript(items, bakedDay = '2026-01-14') {
  const baked = Math.floor(dayStart(bakedDay) / 1000);
  return appScript({ __FEATURED_JSON__: jsonForScript(items), __FEATURED_BAKED_AT__: String(baked) });
}
const sameOrigin = { href: 'https://example.test/index.html', origin: 'https://example.test', protocol: 'https:' };
const requested = [];
const skewedClock = makeClock(FEATURED_NOW - 2 * HOUR);
const corrected = build(pickScript([pickFixture('clock-card', '2026-01-01')]), {
  clock: skewedClock, location: sameOrigin,
  fetch: (url, init) => {
    requested.push({ url, init });
    const date = new Date(FEATURED_NOW + 30_000).toUTCString();
    return Promise.resolve({ ok: true, headers: { get: (name) => name.toLowerCase() === 'date' ? date
      : (name.toLowerCase() === 'age' ? '0' : null) } });
  },
});
check(corrected.api.pickNow() === FEATURED_NOW - 2 * HOUR,
  'the page clock starts at the injected current device time, not the baked timestamp', corrected.api.pickNow());
corrected.clock.advance(30_000, { wall: -HOUR, mono: 30_000, runTimers: false });
check(corrected.api.pickNow() === FEATURED_NOW - 2 * HOUR + 30_000,
  'elapsed time follows the monotonic clock when the device wall clock jumps', corrected.api.pickNow());
await corrected.api.PICK_CLOCK_READY;
check(requested.length === 1 && requested[0].url === sameOrigin.href && requested[0].init.method === 'HEAD'
  && requested[0].init.mode === 'same-origin' && requested[0].init.cache === 'no-store',
  'clock calibration makes one same-origin HEAD request without browser cache', requested.map((r) => [r.url, r.init.method]));
check(Math.abs(corrected.api.pickNow() - (FEATURED_NOW + 30_000)) < 1500,
  'a fresh Date corrects a device clock that was two hours slow', corrected.api.pickNow());

const cachedDeadline = pickFixture('cached-deadline', '2026-01-15', { deadline: FEATURED_NOW / 1000 + 60 });
for (const [name, date] of [['rewritten', FEATURED_NOW], ['retained', FEATURED_NOW - 370_000]]) {
  const cached = build(pickScript([cachedDeadline]), {
    clock: makeClock(FEATURED_NOW), location: sameOrigin,
    fetch: () => Promise.resolve({ ok: true, headers: { get: (header) => header.toLowerCase() === 'date'
      ? new Date(date).toUTCString() : (header.toLowerCase() === 'age' ? '370' : null) } }),
  });
  await cached.api.PICK_CLOCK_READY;
  check(cached.api.pickNow() === FEATURED_NOW && cached.api.pickEntries().length === 1,
    `a cached HEAD with ${name} Date does not distort the clock or expire a live pick`, cached.api.pickNow());
}

const aheadActual = Date.parse('2026-01-05T03:00:00.000Z');
const aheadClock = makeClock(aheadActual + 20 * 864e5);
let resolveAhead;
const ahead = build(pickScript([pickFixture('ahead-card', '2026-01-01', { deadline: aheadActual / 1000 + 5 * 86400 })]), {
  clock: aheadClock, location: sameOrigin, fetch: () => new Promise((resolve) => { resolveAhead = resolve; }),
});
ahead.api.state.sort = 'pick';
ahead.api.refresh();
check(ahead.api.state.entries.length === 0,
  'an ahead-of-time device clock initially excludes an already-ended card');
resolveAhead?.({ ok: true, headers: { get: (name) => name.toLowerCase() === 'date'
  ? new Date(aheadActual).toUTCString() : null } });
await ahead.api.PICK_CLOCK_READY;
check(ahead.api.makeEntries().length === 1,
  'successful clock correction restores an eligible card after the pre-calibration clock was wrong', ahead.api.makeEntries().length);

const failedClock = makeClock(FEATURED_NOW - 1234);
const failedSync = build(pickScript([]), { clock: failedClock, location: sameOrigin, fetch: () => Promise.reject(new Error('offline')) });
await failedSync.api.PICK_CLOCK_READY;
check(failedSync.api.pickNow() === FEATURED_NOW - 1234,
  'failed calibration does not block the page or replace the device-time fallback', failedSync.api.pickNow());
const absentShim = build(pickScript([]), { clock: makeClock(FEATURED_NOW), noAbort: true });
await absentShim.api.PICK_CLOCK_READY;
check(absentShim.api.pickNow() === FEATURED_NOW, 'file/DOM preview without fetch, location, or AbortController remains usable');

const timeoutClock = makeClock(FEATURED_NOW - HOUR);
const timeoutBuild = build(pickScript([]), { clock: timeoutClock, location: sameOrigin, fetch: () => new Promise(() => {}) });
timeoutClock.advance(5000);
await timeoutBuild.api.PICK_CLOCK_READY;
check(timeoutBuild.api.pickNow() === FEATURED_NOW - HOUR + 5000,
  'a stalled HEAD request times out and leaves the advancing local clock usable', timeoutBuild.api.pickNow());

const manyPicks = Array.from({ length: 45 }, (_, i) => pickFixture(`live-${i}`, '2026-01-15'));
manyPicks.push(pickFixture('unrendered-deadline', '2026-01-15', { deadline: FEATURED_NOW / 1000 + 10 }));
manyPicks.push(pickFixture('unrendered-life-expired', '2025-12-31'));
const resultBuild = build(pickScript(manyPicks), { clock: makeClock(FEATURED_NOW) });
resultBuild.api.state.sort = 'pick'; resultBuild.api.refresh();
check(resultBuild.api.state.entries.length === 46,
  'the result set excludes a 15-day-old pick before rendering and keeps a future deadline',
  resultBuild.api.state.entries.map((x) => `${x.c.dupkey}:${resultBuild.api.listedDayOf(x.c)}:${resultBuild.api.pickAgeDays(x.c,resultBuild.api.pickNow())}`));
check(resultBuild.api.state.shown === 40 && resultBuild.doc.getElementById('count').textContent === '精选 46 项',
  'the pick counter and first-page limit use the filtered result set', `${resultBuild.api.state.shown}/${resultBuild.doc.getElementById('count').textContent}`);
resultBuild.clock.advance(11_000, { runTimers: false });
resultBuild.api.tickPickCountdowns();
check(resultBuild.api.state.entries.length === 45 && resultBuild.doc.getElementById('count').textContent === '精选 45 项',
  'an unrendered card is removed from the result set as soon as its deadline passes', resultBuild.api.state.entries.length);
resultBuild.api.state.shown = resultBuild.api.state.entries.length;
resultBuild.api.refresh();
check(resultBuild.api.state.entries.length === 45 && resultBuild.api.state.entries.every((x) => x.c.dupkey !== 'F:unrendered-deadline'),
  'refreshing and loading results never resurrects an expired card');

const legacyCard = pickFixture('legacy-cross-year', '2025-12-31', { legacy: true, left: 1, bakedDay: '2026-01-14' });
const legacy = build(pickScript([legacyCard], '2026-01-14'), { clock: makeClock(Date.parse('2026-01-14T03:59:00.000Z')) });
const legacyHTML = legacy.api.renderCard(legacyCard);
check(legacyHTML.includes('剩 1 天') && legacyHTML.includes('上架 12-31'),
  'legacy f.on/f.left plus baked date restores the previous-year listing day', legacyHTML.match(/pick-life[^>]*>([^<]+)/)?.[1]);
check(legacyHTML.includes('今日上新') === false,
  'a legacy pick with one day left is not labeled 今日上新');
const dayCard = pickFixture('day-new', '2026-01-15');
const dayClock = makeClock(Date.parse('2026-01-15T15:59:59.000Z'));
const dayBuild = build(pickScript([dayCard]), { clock: dayClock });
check(dayBuild.api.renderCard(dayCard).includes('今日上新'), 'a listing opened on its Beijing calendar day is 今日上新');
dayClock.advance(2000, { wall: 2000, mono: 2000, runTimers: false });
check(!dayBuild.api.renderCard(dayCard).includes('今日上新') && dayBuild.api.renderCard(dayCard).includes('剩 14 天'),
  'crossing Beijing midnight removes 今日上新 and decrements remaining lifetime');
check(dayBuild.api.pickEntries().length === 1, 'the pick remains eligible before the 15th Beijing listing day');
dayClock.advance(14 * 864e5, { runTimers: false });
check(dayBuild.api.pickEntries().length === 0, 'the card leaves the result set on its 15th Beijing listing day');

console.log();
console.log(failed ? `${failed} FAILURE(S) / ${checked} checks` : `all ${checked} page-JS checks passed`);
process.exit(failed ? 1 : 0);
