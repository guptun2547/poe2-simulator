"use strict";

const $ = (id) => document.getElementById(id);
const MAX_SUPPORTS = 5;
const NONE = "None";
let source = "";
let base = null;      // the build as imported
let after = null;     // the same build with the changes, or null
let run = 0;          // only the newest simulation may draw
let timer = 0;
let changes = emptyChanges();

function emptyChanges() { return { runes: {}, items: {}, gems: {} }; }

/* ---------- language ---------- */
// Every text is written as an English/Thai pair where it is used: tr() for now, both() for texts that are kept
const LANGS = ["en", "th"];
let lang = "en";
try { if (LANGS.includes(localStorage.getItem("lang"))) lang = localStorage.getItem("lang"); } catch { /* English */ }
const both = (en, th) => ({ en, th });
const pick = (text) => (text && typeof text === "object" ? text[lang] : text);
const tr = (en, th) => (lang === "th" ? th : en);
class PageError extends Error {
  constructor(text) { super(text.en || text); this.text = text; }
}

// Builds come from other people: every text goes in as text, never as HTML
function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key === "on") node.addEventListener(value[0], value[1]);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...kids.flat().filter((kid) => kid !== null && kid !== undefined && kid !== false));
  return node;
}

/* ---------- numbers ---------- */
function num(value, digits = 0) {
  if (value === null || value === undefined) return "–";
  return Number(value).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: digits });
}
function signed(value, digits = 0) {
  const text = num(Math.abs(value), digits);
  return (value < 0 ? "−" : "+") + text;
}
// better: 1 when more is good, -1 when less is good, 0 when it depends
function delta(before, now, { digits = 0, better = 1, unit = "", percent = false } = {}) {
  if (!after || before === null || before === undefined || now === null || now === undefined) return null;
  const step = now - before;
  if (Math.abs(step) < 0.5 * 10 ** -digits) return null;
  let text = signed(step, digits) + unit;
  if (percent && before) text = `${signed((step / Math.abs(before)) * 100, 1)}%`;
  const tone = better === 0 ? "neutral" : step * better > 0 ? "up" : "down";
  return el("span", { className: `delta ${tone}` }, text);
}

/* ---------- server ---------- */
// The server answers in English and names the problem; these are the same messages in Thai
const SERVER_ERRORS_TH = {
  empty: () => "ยังไม่ได้แปะโค้ด PoB",
  character_page: () => "หน้าตัวละครของ poe.ninja ดึงตรงไม่ได้ ให้เปิดหน้านั้น กดคัดลอกโค้ด Path of Building แล้วเอาโค้ดมาแปะ",
  unsupported_site: () => "ไม่รองรับเว็บนี้ ใช้ลิงก์ poe.ninja/poe2/pob, pobb.in, maxroll หรือ poe2db หรือแปะโค้ด PoB แทน",
  download: (detail) => `โหลดบิลด์จากลิงก์นี้ไม่ได้ (${detail}) ลองแปะโค้ด PoB แทน`,
  bad_code: () => "โค้ดนี้อ่านไม่ได้ อาจคัดลอกมาไม่ครบ ลองกดคัดลอกจาก PoB ใหม่แล้วแปะทั้งหมด",
  not_a_build: () => "ข้อความนี้ไม่ใช่บิลด์จาก Path of Building",
  old_tree: (detail) => `บิลด์นี้ใช้ passive tree เวอร์ชัน ${detail} ซึ่งเว็บนี้ไม่มีข้อมูล รองรับบิลด์ตั้งแต่แพตช์ 1.0 ขึ้นไป`,
  no_change: () => "ยังไม่ได้เลือกสิ่งที่จะเปลี่ยน",
  unknown_change: (detail) => `ไม่รู้จักการเปลี่ยนแบบนี้: ${detail}`,
  bad_change: () => "รูปแบบการเปลี่ยนไม่ถูกต้อง",
  too_long: () => "โค้ดยาวเกินไป",
  bad_request: () => "คำขอไม่ถูกต้อง",
  engine: (detail) => `เอนจินคำนวณบิลด์นี้ไม่สำเร็จ${detail ? `: ${detail}` : ""}`,
};
async function ask(path, body) {
  let response, data;
  try {
    response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new PageError(both("The simulator cannot be reached. Check your connection, or that pob_web.py is still running.", "ติดต่อตัวจำลองไม่ได้ เช็กอินเทอร์เน็ต หรือดูว่า pob_web.py ยังเปิดอยู่ไหม"));
  }
  try {
    data = await response.json();
  } catch {  // the hosting service answers in its own words when a request takes too long or is too large
    throw new PageError(both(`The server stopped before it had an answer (HTTP ${response.status}). Try again.`, `เซิร์ฟเวอร์หยุดก่อนคำนวณเสร็จ (HTTP ${response.status}) ลองใหม่อีกครั้ง`));
  }
  if (!response.ok) {
    const thai = SERVER_ERRORS_TH[data.code], english = data.error || "The calculation failed.";
    throw new PageError(both(english, thai ? thai(data.detail || "") : english));
  }
  return data;
}
let lastStatus = "";
function say(text, isError = false) {
  lastStatus = text;
  $("status").textContent = pick(text);
  $("status").classList.toggle("error", isError);
}

async function load(text) {
  const mine = ++run;
  clearTimeout(timer);
  say(both("Reading the build…", "กำลังอ่านบิลด์…"));
  try {
    const data = await ask("/api/build", { source: text });
    if (mine !== run) return;
    source = text; base = data; after = null; changes = emptyChanges();
    try { localStorage.setItem("pob-source", text); } catch { /* the page works without it */ }
    say("");
    $("import").hidden = true; $("view").hidden = false; $("again").hidden = false;
    document.body.classList.add("loaded");
    draw();
  } catch (error) {
    if (mine === run) say(error.text || error.message, true);
  }
}

function changed() {
  drawParts();
  drawChanges();
  clearTimeout(timer);
  const mutations = toMutations();
  const mine = ++run;
  if (!mutations) { after = null; say(""); draw(); return; }
  say(both("Simulating…", "กำลังจำลอง…"));
  timer = setTimeout(async () => {
    try {
      const result = await ask("/api/whatif", { source, mutations });
      if (mine !== run) return;
      if ((result.errors || []).length) {
        const list = (language) => result.errors.map((e) => e.replace(/^Failed to parse item for (.*)$/, (_, slot) => (language === "th"
          ? `อ่านข้อความไอเทมที่${slotLabel(slot, "th")}ไม่ออก` : `the item text for ${slotLabel(slot, "en")} cannot be read`))).join(", ");
        throw new PageError(both(`This change is not possible: ${list("en")}`, `เปลี่ยนแบบนี้ไม่ได้: ${list("th")}`));
      }
      after = result;
      say("");
    } catch (error) {
      if (mine !== run) return;
      after = null;
      say(error.text || error.message, true);
    }
    draw();
  }, 350);
}

/* ---------- changes ---------- */
const skillOf = (index) => base.state.skills.find((s) => s.groupIndex === index);
const mainGem = (skill) => skill.gems.find((g) => !g.isSupport) || null;
const supportsOf = (skill) => skill.gems.filter((g) => g.isSupport).map((g) => g.name);

function gemEdit(skill) {
  const gem = mainGem(skill) || {};
  return changes.gems[skill.groupIndex] || {
    level: gem.level, corruptLevel: gem.corruptLevel || 0, quality: gem.quality || 0, supports: supportsOf(skill), added: [],
  };
}
function setGem(skill, patch) {
  const next = { ...gemEdit(skill), ...patch };
  const gem = mainGem(skill) || {};
  const same = next.level === gem.level && next.corruptLevel === (gem.corruptLevel || 0) && next.quality === (gem.quality || 0)
    && !next.added.length && supportsOf(skill).every((name, i) => next.supports[i] === name);
  if (same) delete changes.gems[skill.groupIndex]; else changes.gems[skill.groupIndex] = next;
  changed();
}

function gemMutations(index, edit) {
  const skill = skillOf(index), gem = mainGem(skill) || {}, list = [], groupIndex = skill.groupIndex;
  const stats = {};
  if (edit.level !== gem.level) stats.level = edit.level;
  if (edit.corruptLevel !== (gem.corruptLevel || 0)) stats.corruptLevel = edit.corruptLevel;
  if (edit.quality !== (gem.quality || 0)) stats.quality = edit.quality;
  if (Object.keys(stats).length) list.push({ groupIndex, ...stats });
  supportsOf(skill).forEach((from, i) => {
    const to = edit.supports[i];
    if (to === null) list.push({ groupIndex, removeSupport: from });
    else if (to !== from) list.push({ groupIndex, swapSupport: { from, to } });
  });
  for (const name of edit.added) list.push({ groupIndex, addSupport: { name } });
  return list;
}

function toMutations() {
  const out = {};
  const items = Object.entries(changes.items).map(([slotName, rawText]) => ({ slotName, rawText }));
  const runes = Object.entries(changes.runes).map(([slotName, list]) => ({ slotName, runes: list }));
  const gems = Object.entries(changes.gems).flatMap(([index, edit]) => gemMutations(Number(index), edit));
  if (items.length) out.replaceItems = items;
  if (runes.length) out.setRunes = runes;
  if (gems.length) out.setGems = gems;
  return Object.keys(out).length ? out : null;
}

function describeChanges() {
  const rows = [];
  for (const [slot, text] of Object.entries(changes.items)) {
    rows.push([`${slotLabel(slot)}: ${tr("equip", "ใส่")} ${itemTitle(text)}`, () => { delete changes.items[slot]; }]);
  }
  for (const [slot, list] of Object.entries(changes.runes)) {
    const old = base.items.find((i) => i.slotName === slot).runes;
    list.forEach((name, i) => {
      if (name !== old[i]) rows.push([`${slotLabel(slot)}: ${runeLabel(old[i])} → ${runeLabel(name)}`, () => setRune(slot, i, old[i], false)]);
    });
  }
  for (const [index, edit] of Object.entries(changes.gems)) {
    const skill = skillOf(Number(index)), gem = mainGem(skill) || {}, put = (patch) => () => setGem(skill, patch);
    const label = (level, corrupt) => `${level}${corrupt ? ` (${signed(corrupt)} corrupt)` : ""}`;
    const oldCorrupt = gem.corruptLevel || 0;
    if (edit.level !== gem.level || edit.corruptLevel !== oldCorrupt) {
      rows.push([`${skill.skillName}: ${tr("level", "เลเวล")} ${label(gem.level, oldCorrupt)} → ${label(edit.level, edit.corruptLevel)}`, put({ level: gem.level, corruptLevel: oldCorrupt })]);
    }
    if (edit.quality !== (gem.quality || 0)) rows.push([`${skill.skillName}: ${tr("quality", "คุณภาพ")} ${gem.quality || 0}% → ${edit.quality}%`, put({ quality: gem.quality || 0 })]);
    supportsOf(skill).forEach((from, i) => {
      if (edit.supports[i] === from) return;
      const back = [...edit.supports]; back[i] = from;
      rows.push([`${skill.skillName}: ${from} → ${edit.supports[i] || tr("removed", "ถอดออก")}`, put({ supports: back })]);
    });
    edit.added.forEach((name) => rows.push([`${skill.skillName}: ${tr("add", "เพิ่ม")} ${name}`, put({ added: edit.added.filter((n) => n !== name) })]));
  }
  return rows;
}

function setRune(slot, socket, name, redraw = true) {
  const item = base.items.find((i) => i.slotName === slot);
  const list = [...(changes.runes[slot] || item.runes)];
  list[socket] = name;
  if (list.every((rune, i) => rune === item.runes[i])) delete changes.runes[slot]; else changes.runes[slot] = list;
  if (redraw) changed();
}

/* ---------- labels ---------- */
const SLOTS = {
  "Weapon 1": both("Weapon, set 1", "อาวุธชุด 1"), "Weapon 2": both("Off hand, set 1", "มือรองชุด 1"),
  "Weapon 1 Swap": both("Weapon, set 2", "อาวุธชุด 2"), "Weapon 2 Swap": both("Off hand, set 2", "มือรองชุด 2"),
  Helmet: both("Helmet", "หมวก"), "Body Armour": both("Body Armour", "เกราะ"), Gloves: both("Gloves", "ถุงมือ"), Boots: both("Boots", "รองเท้า"),
  Amulet: both("Amulet", "สร้อย"), Belt: both("Belt", "เข็มขัด"),
};
function slotLabel(slot, language = lang) {
  if (SLOTS[slot]) return SLOTS[slot][language];
  const name = slot.replace(/^Jewel .*/, "Jewel");
  return language === "th" ? name.replace(/^Ring /, "แหวน ").replace(/^Flask /, "ขวด ") : name;
}
const runeLabel = (name) => (!name || name === NONE ? tr("Empty socket", "ช่องว่าง") : name);
function itemTitle(text) {
  const lines = text.split(/\r?\n/).map((l) => l.trim());
  const at = lines.findIndex((l) => l.startsWith("Rarity:"));
  return (at >= 0 && lines[at + 1]) || tr("Pasted item", "ไอเทมที่แปะ");
}
const hasTwoSets = () => base.items.some((i) => /Swap$/.test(i.slotName));
const weaponName = (slot) => { const item = base.items.find((i) => i.slotName === slot); return item ? item.name : ""; };
// What the main figure is called, and what it counts
const METRICS = {
  ComboIgniteDPS: [both("Ignite per second", "Ignite ต่อวินาที"), both("the damage per second of one Ignite while it burns, from the oil and the shot that lights it together. It is not an average over a fight", "ดาเมจต่อวินาทีของไฟก้อนเดียวตอนกำลังไหม้ รวมน้ำมันกับกระสุนที่จุดไฟแล้ว ไม่ใช่ค่าเฉลี่ยทั้งไฟต์")],
  FullDPS: [both("Full DPS", "DPS รวมทุกสกิล"), both("every skill ticked as Include in Full DPS in PoB, as if all were used at the same time", "รวมทุกสกิลที่ติ๊ก Include in Full DPS ไว้ใน PoB โดยถือว่าใช้ทุกสกิลไปพร้อมกัน")],
  MinionCombinedDPS: [both("Minion DPS", "DPS มินเนียน"), both("all minions hitting the same target all the time", "มินเนียนทุกตัวตีเป้าเดียวกันตลอดเวลา")],
  WithIgniteDPS: [both("DPS with Ignite", "DPS รวม Ignite"), both("hit damage plus Ignite while the skill is used without a pause", "ดาเมจจากการตีบวก Ignite โดยใช้สกิลนี้ไม่หยุด")],
  WithPoisonDPS: [both("DPS with Poison", "DPS รวมพิษ"), both("hit damage plus Poison while the skill is used without a pause", "ดาเมจจากการตีบวกพิษ โดยใช้สกิลนี้ไม่หยุด")],
  WithBleedDPS: [both("DPS with Bleed", "DPS รวม Bleed"), both("hit damage plus Bleed while the skill is used without a pause", "ดาเมจจากการตีบวก Bleed โดยใช้สกิลนี้ไม่หยุด")],
  TotalDotDPS: [both("Damage over time DPS", "DPS ดาเมจต่อเนื่อง"), both("the damage over time while the skill's effect is on the enemy", "ดาเมจต่อเนื่องตอนที่ผลของสกิลยังติดอยู่บนศัตรู")],
  MergedWithIgniteDPS: [both("DPS with Ignite", "DPS รวม Ignite"), both("hit damage when the projectiles merge into one hit, plus the Ignite of that hit, while the skill is used without a pause", "ดาเมจจากการตีเมื่อเศษกระสุนรวมเป็นการโดนครั้งเดียว บวก Ignite จากการโดนนั้น โดยใช้สกิลนี้ไม่หยุด")],
  MergedTotalDPS: [both("DPS with merged projectiles", "DPS รวมเศษกระสุน"), both("hit damage when the projectiles merge into one hit and the skill is used without a pause", "ดาเมจจากการตีเมื่อเศษกระสุนรวมเป็นการโดนครั้งเดียว โดยใช้สกิลนี้ไม่หยุด")],
  CombinedDPS: [both("DPS", "DPS"), both("hits and lasting effects of the main skill while it is used without a pause", "ดาเมจจากการตีและผลต่อเนื่องของสกิลหลัก โดยใช้สกิลนี้ไม่หยุด")],
  TotalDPS: [both("Hit DPS", "DPS จากการตี"), both("hit damage of the main skill while it is used without a pause", "ดาเมจจากการตีของสกิลหลัก โดยใช้สกิลนี้ไม่หยุด")],
};
const comboOf = (state) => ((state || {}).combos || [])[0];
const isCombo = () => (base.state.primaryMetric || {}).name === "ComboIgniteDPS" && Boolean(comboOf(base.state));

/* ---------- drawing ---------- */
function draw() { drawHead(); drawDps(); drawNotes(); drawChanges(); drawStats(); drawParts(); }

// "Snipe: Icy Blast": a skill can have several parts and the figure counts only one of them
function mainSource(pm) {
  const skill = pm.statSetIndex && skillOf(pm.groupIndex);
  const part = skill && skill.statSets.length > 1 && skill.statSets.find((s) => s.statSetIndex === pm.statSetIndex);
  return part ? `${pm.skillName}: ${part.label}` : pm.skillName;
}

function drawHead() {
  const c = base.state.character;
  $("who").textContent = `${c.ascendClassName && c.ascendClassName !== "None" ? c.ascendClassName : c.className}, ${tr("level", "เลเวล")} ${c.level}, ${c.allocatedNodes} ${tr("passives", "passive")}`;
  const pm = base.state.primaryMetric || {}, now = after ? after.state : base.state;
  const two = hasTwoSets();
  const figures = [];
  const add = (name, before, value, options, sub) => figures.push(el("div", { className: "figure" },
    el("div", { className: "name" }, name),
    el("div", { className: "value" }, `${options.signed && value > 0 ? "+" : ""}${num(value, options.digits)}${options.unit || ""}`.replace("-", "−")),
    delta(before, value, options), sub && el("div", { className: "sub" }, sub)));
  if (pm.missing) figures.push(el("div", { className: "figure" }, el("div", { className: "name" }, "DPS"),
    el("div", { className: "value none" }, tr("Cannot be estimated", "ประเมินไม่ได้")), el("div", { className: "sub" }, tr("See the skills below", "ดูเหตุผลรายสกิลด้านล่าง"))));
  else add(`${pm.perUse ? tr("Damage of one use", "ดาเมจต่อการใช้หนึ่งครั้ง") : pick((METRICS[pm.name] || [])[0]) || pm.name || tr("Damage", "ดาเมจ")} (${tr("estimate", "ประมาณ")})`,
    pm.value, after ? after.primaryMetric.value : pm.value, { percent: true }, mainSource(pm));
  if (isCombo()) {
    const c1 = comboOf(base.state), c2 = comboOf(now) || c1;
    add(tr("Total per Ignite", "รวมต่อการจุดไฟหนึ่งครั้ง"), c1.TotalDamagePerIgnite, c2.TotalDamagePerIgnite, { percent: true }, tr(`if it burns for the full ${num(c2.EffectiveIgniteDuration, 1)} s`, `ถ้าไหม้ครบ ${num(c2.EffectiveIgniteDuration, 1)} วิ`));
  }
  const w1 = base.state.ws1, w2 = base.state.ws2, n1 = now.ws1, n2 = now.ws2, main = two ? [w2, n2] : [w1, n1];
  add("EHP", main[0].TotalEHP, main[1].TotalEHP, { percent: true }, two ? weaponName("Weapon 1 Swap") || tr("Set 2", "ชุด 2") : "");
  add("Life", main[0].Life, main[1].Life, {});
  const regen = { digits: 1, signed: true };
  if (two) {
    add(tr("Life regen, set 1", "Life regen ชุด 1"), w1.LifeRegenRecovery, n1.LifeRegenRecovery, regen, weaponName("Weapon 1"));
    add(tr("Life regen, set 2", "Life regen ชุด 2"), w2.LifeRegenRecovery, n2.LifeRegenRecovery, regen, weaponName("Weapon 1 Swap"));
  } else add("Life regen", w1.LifeRegenRecovery, n1.LifeRegenRecovery, regen, tr("per second", "ต่อวินาที"));
  add("Chaos res", main[0].ChaosResist, main[1].ChaosResist, { unit: "%" });
  $("headline").replaceChildren(...figures);
}

// PoB's own sentence is kept unless it is one of the common ones about the weapon
function problemText({ code, text = "" }) {
  if (code === "minion") return tr("PoB cannot calculate this companion yet", "PoB ยังคำนวณดาเมจของ companion ตัวนี้ไม่ได้");
  return /weapon/i.test(text) ? tr("Cannot be used with the equipped weapon", "ใช้กับอาวุธที่ใส่อยู่ไม่ได้") : text;
}

// Every skill that deals damage with its strongest part, like the skill list of PoB, then the ones without a figure
function drawDps() {
  const now = after ? after.state : base.state, two = hasTwoSets(), rows = [], missing = [];
  const strongest = (skill) => skill && skill.statSets.reduce((a, b) => ((b.EstimatedDPS || 0) > (a.EstimatedDPS || 0) || (!a.EstimatedDPS && !b.EstimatedDPS && (b.AverageHit || 0) > (a.AverageHit || 0)) ? b : a), {});
  for (const skill of now.skills.filter((s) => !s.isDefault)) {
    const part = strongest(skill), old = strongest(skillOf(skill.groupIndex)) || {};
    if (skill.problem) missing.push(skill);
    else if (part.EstimatedDPS || (part.perUse && !part.noHit && part.AverageHit)) rows.push({ skill, part, value: part.EstimatedDPS || 0, before: old.EstimatedDPS || 0 });
  }
  rows.sort((a, b) => b.value - a.value || (b.part.AverageHit || 0) - (a.part.AverageHit || 0));
  const line = (name, sub, cells, before, value) => el("tr", {}, el("th", { scope: "row" }, name, sub && el("small", {}, sub)),
    cells.map((v) => el("td", {}, v ? num(v) : "–")), el("td", { className: "total" }, value ? num(value) : "–", delta(before, value, { percent: true })));
  const body = rows.map(({ skill, part, value, before }) => line(skill.skillName,
    [skill.statSets.length > 1 && part.label, two && `${tr("set", "ชุด")} ${skill.ws}`, part.Minion && tr("minions", "มินเนียน"), part.perUse && !value && tr("no DPS: it depends on how often it triggers", "ไม่มี DPS เพราะขึ้นกับว่าทำงานบ่อยแค่ไหน")].filter(Boolean).join(", "),
    part.Minion ? [0, 0, 0] : [part.MergedAverageHit || part.AverageHit, part.MergedTotalDPS || part.TotalDPS, part.isMerging && part.MergedWithIgniteDPS > part.MergedTotalDPS ? part.MergedWithIgniteDPS - part.MergedTotalDPS : value && part.TotalDotDPS], before, value));
  if (isCombo()) {
    const c1 = comboOf(base.state), c2 = comboOf(now) || c1;
    body.unshift(line(`${c2.setupSkill} + ${c2.detonatorSkill}`, tr("while one Ignite burns", "ช่วงที่ไฟหนึ่งก้อนกำลังไหม้"), [0, 0, c2.ComboIgniteDPS], c1.ComboIgniteDPS, c2.ComboIgniteDPS));
  }
  const parts = [el("h2", {}, tr("Estimated DPS by skill", "DPS โดยประมาณ แยกรายสกิล"))];
  if (body.length) parts.push(el("div", { className: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, [tr("Skill", "สกิล"), tr("Per hit", "ต่อครั้ง"), tr("Hit DPS", "DPS จากการตี"), tr("Ignite and other DoT", "Ignite และดาเมจต่อเนื่อง"), tr("Estimated DPS", "DPS ประมาณ")].map((t) => el("th", { scope: "col" }, t)))),
    el("tbody", {}, body))));
  if (missing.length) {
    const reasons = new Map();
    for (const s of missing) { const why = problemText(s.problem); reasons.set(why, [...(reasons.get(why) || []), s.skillName]); }
    parts.push(el("p", {}, tr("No figure for these skills:", "สกิลที่ไม่มีตัวเลข:")), el("ul", {}, [...reasons].map(([why, names]) => el("li", {}, `${names.join(", ")}: ${why}`))));
  }
  const saved = base.initMeta.exportCheck || {};
  if (saved.savedDPS && rows.some((r) => r.skill.skillName === saved.savedSkill)) parts.push(el("p", {}, tr(
    `PoB showed ${num(saved.savedDPS)} for ${saved.savedSkill}, with the enemy set in that build. Here no enemy defences are taken off, so the figure can differ.`,
    `PoB แสดง ${saved.savedSkill} ไว้ ${num(saved.savedDPS)} ตามศัตรูที่ตั้งในบิลด์นั้น ส่วนหน้านี้ไม่หักการป้องกันของศัตรู เลขจึงต่างกันได้`)));
  parts.push(el("p", {}, tr("Each figure is the strongest part of that skill used without a pause. Do not add them up.", "แต่ละค่าคือส่วนที่แรงสุดของสกิลนั้นเมื่อใช้ไม่หยุด ไม่ควรเอามาบวกกัน")));
  $("dps").replaceChildren(...parts);
}

function drawNotes() {
  const now = after || base.state, notes = [];
  // "[WS1] Dex 62/82" -> one line for each weapon set
  const short = {};
  for (const text of now.breaks || []) {
    const [, set, rest] = text.match(/^\[(.*?)\] (.*)$/) || [null, "", text];
    if (set === "WS2" && !hasTwoSets()) continue;
    (short[set] = short[set] || []).push(rest.replace(/^(\w+) (-?\d+)\/(\d+)$/, tr("$1 $2 of $3 needed", "$1 มี $2 ต้องใช้ $3")).replace(/^(Fire|Cold)Res/, "$1 res").replace(/^LightRes/, "Lightning res").replace(/^Spirit (-\d+)$/, tr("Spirit too low ($1)", "Spirit ขาด ($1)")));
  }
  for (const [set, list] of Object.entries(short)) notes.push(el("p", { className: "note" }, `${tr("Too low", "ค่าของตัวละครยังไม่พอ")}${hasTwoSets() ? set.replace("WS", tr(" in set ", " ชุด ")) : ""}: ${list.join(", ")}`));
  for (const h of now.hazards || []) {
    const text = h.code === "BABY_IGNITE_HAZARD" ? tr(
      `Baby Ignite risk: ${h.skillName} has a ${num(h.igniteChance, 1)}% chance to Ignite with its own hit, which can take the place of the main Ignite`,
      `เสี่ยง Baby Ignite: ${h.skillName} โดนศัตรูแล้วมีโอกาสติดไฟเอง ${num(h.igniteChance, 1)}% ซึ่งจะไปแย่ง Ignite หลัก`) : h.message;
    notes.push(el("p", { className: "note" }, text));
  }
  for (const text of (after && after.warnings) || []) {
    const over = text.match(/^More runes than the game allows: (.*)/), many = text.match(/^(.*) now has (\d+) supports/), missed = text.match(/that PoB does not count: (.*)/);
    notes.push(el("p", { className: "note" }, over ? tr(`More copies than the game allows: ${over[1]}`, `ใส่ซ้ำเกินที่เกมอนุญาต: ${over[1]}`) : many ? tr(`${many[1]} has ${many[2]} supports, the game allows ${MAX_SUPPORTS}`, `${many[1]} มีซัพพอร์ต ${many[2]} ตัว เกมใส่ได้ ${MAX_SUPPORTS}`)
      : missed ? tr(`Modifiers that are not calculated: ${missed[1]}`, `ม็อดที่ไม่ได้ถูกคำนวณ: ${missed[1]}`) : text));
  }
  const check = base.initMeta.exportCheck || {};
  if (check.different) {
    const list = (check.mismatches || []).map((m) => `${m.stat} ${num(m.export, 1)} → ${num(m.engine, 1)}`).join(", ");
    notes.push(el("details", { className: "note" }, el("summary", {}, tr(`These figures may be off: ${check.different} of ${check.compared} values differ from the ones PoB saved`, `เลขของบิลด์นี้อาจคลาดเคลื่อน เพราะ ${check.different} จาก ${check.compared} ค่าไม่ตรงกับที่ PoB บันทึกไว้`)), el("p", {}, `${tr("PoB → this page", "PoB → หน้านี้")}: ${list}`)));
  }
  if (notes.length) notes.unshift(el("h2", {}, tr("Check before you trust the figures", "ควรตรวจก่อนเชื่อตัวเลข")));
  const missing = drawUncounted();
  if (missing) notes.push(missing);
  const facts = [];
  if (check.compared && !check.different) facts.push(tr(`All ${check.compared} values that PoB saved in the code match the ones calculated here`, `ค่าทั้ง ${check.compared} ตัวที่ PoB บันทึกมาในโค้ดตรงกับที่คำนวณได้`));
  const metric = METRICS[(base.state.primaryMetric || {}).name];
  if (metric && !(base.state.primaryMetric || {}).missing && !(base.state.primaryMetric || {}).perUse) facts.push(tr(`${metric[0].en} is ${metric[1].en}`, `${metric[0].th} คือ${metric[1].th}`));
  facts.push(tr("Only the build counts: enemy resistances, armour and evasion take nothing away, and everything the build can switch on is on. Every build is measured the same way",
    "คิดจากบิลด์อย่างเดียว ไม่หักความต้านทาน เกราะ หรือการหลบของศัตรู และเปิดทุกอย่างของบิลด์เต็มที่ ทุกบิลด์จึงใช้เกณฑ์เดียวกัน"));
  const pm = base.state.primaryMetric || {};
  if (hasTwoSets()) facts.push(tr("A skill that works with both weapon sets is measured with the set that is stronger for it", "สกิลที่ใช้ได้ทั้งสองชุดอาวุธ จะคิดด้วยชุดที่แรงกว่าสำหรับสกิลนั้น"));
  if (!pm.missing && mainSource(pm) !== pm.skillName) facts.push(tr(`${pm.skillName} has several parts and the main figure is the strongest one only. If that part has a condition, such as a Frozen enemy, the figure is higher than what you can keep up. The other parts are in the skills tab`,
    `${pm.skillName} มีหลายส่วน ตัวเลขหลักคือส่วนที่แรงสุดส่วนเดียว ถ้าส่วนนั้นมีเงื่อนไข เช่น ต้องแช่แข็งศัตรูก่อน เลขจะสูงกว่าที่ทำได้ต่อเนื่อง ดูส่วนอื่นได้ในแท็บสกิล`));
  const ticked = (base.profMeta || {}).exportedConditions || [];
  if (ticked.length) facts.push(tr(`Conditions ticked in PoB that still apply: ${ticked.join(", ")}`,
    `เงื่อนไขที่ติ๊กมาจาก PoB และยังมีผล: ${ticked.join(", ")}`));
  if (isCombo()) {
    const c = comboOf(after ? after.state : base.state);
    facts.push(tr(`The oil part is uncertain. The game calls it unscalable without saying from what. If Ignite Magnitude does not apply to it, the figure is ${num(c.ComboIgniteDPSOilUnscaled)}`,
    `ส่วนของน้ำมันยังไม่แน่นอน เกมเขียนว่า unscalable แต่ไม่บอกว่าไม่คูณกับอะไร ถ้า Ignite Magnitude ไม่คูณส่วนนี้ ดาเมจจะเหลือ ${num(c.ComboIgniteDPSOilUnscaled)}`));
  }
  if (isCombo() && comboOf(base.state).emergencyReloadPct) {
    const c = comboOf(after ? after.state : base.state), reload = base.state.skills.find((x) => x.skillName === "Emergency Reload");
    const wait = reload && reload.statSets[0] && reload.statSets[0].Cooldown;
    facts.push(tr(`The main figure includes the ${num(c.emergencyReloadPct)}% bolt bonus of Emergency Reload, which is ready ${wait ? `every ${num(wait, 1)} s` : "from time to time"}. Without it the figure is ${num(c.ComboIgniteDPSNoReload)}`,
    `ตัวเลขหลักรวมโบนัสกระสุน ${num(c.emergencyReloadPct)}% ของ Emergency Reload แล้ว ซึ่งกดได้${wait ? `ทุก ${num(wait, 1)} วิ` : "เป็นช่วง ๆ"} ครั้งที่ไม่ได้กด ดาเมจจะเหลือ ${num(c.ComboIgniteDPSNoReload)}`));
  }
  if (isCombo() && comboOf(base.state).heatIgnitePct) {
    const c = comboOf(after ? after.state : base.state);
    facts.push(tr(`The main figure includes ${num(c.heatIgnitePct)}% Ignite Magnitude from Heat. Build 5 Heat with a skill such as Rapid Shot before every Ignite. Without it the figure is ${num(c.ComboIgniteDPSNoHeat)}`,
    `ตัวเลขหลักรวม Ignite Magnitude ${num(c.heatIgnitePct)}% จาก Heat แล้ว ต้องยิงสกิลที่สร้าง Heat อย่าง Rapid Shot ให้ได้ 5 Heat ก่อนทุกครั้ง ถ้าไม่ได้สะสม ดาเมจจะเหลือ ${num(c.ComboIgniteDPSNoHeat)}`));
  }
  const config = (base.profMeta || {}).appliedConfig || {};
  if (base.state.ws1.MaximumRage || base.state.ws2.MaximumRage) facts.push(tr("Life regen already includes the Life that skills such as Berserk take at full Rage",
    "Life regen หักเลือดที่สกิลอย่าง Berserk กินตอน Rage เต็มแล้ว"));
  if (config.conditionEnemyInPresence) facts.push(tr("The enemy is taken to be in your Presence",
    "ถือว่าศัตรูอยู่ในระยะ Presence"));
  const locks = Object.entries((base.profMeta || {}).appliedSkillLocks || {}).filter(([, l]) => l.set1 !== l.set2);
  if (locks.length) facts.push(`${tr("Used in one weapon set only", "เปิดเฉพาะชุดอาวุธ")}: ${locks.map(([name, l]) => `${name} (${tr("set", "ชุด")} ${l.set1 ? 1 : 2})`).join(", ")}`);
  facts.push(tr("Modifiers with a dotted underline are not counted by PoB",
    "ม็อดที่ขีดเส้นประใต้คือม็อดที่ PoB ไม่ได้นับ"));
  if (base.state.skills.some((s) => s.statSets.some((x) => x.doubleMergingChance > 0))) facts.push(tr("The one exception is the chance of Merging skills to double their projectiles, which the combo damage includes",
    "ยกเว้นโอกาส double ของสกิล Merging ซึ่งคิดรวมในดาเมจคอมโบแล้ว"));
  const wasOpen = $("notes").querySelector("details.basis")?.open || false;
  notes.push(el("details", { className: "about basis", open: wasOpen }, el("summary", {}, tr("How these figures are worked out", "ตัวเลขนี้คิดจากอะไร")), el("ul", {}, facts.map((t) => el("li", {}, t)))));
  $("notes").replaceChildren(...notes);
}

const KINDS = { passive: "Passive", ascendancy: "Ascendancy", quest: both("Act reward", "รางวัล act"), item: both("Item", "ไอเทม"), gem: both("Gem", "เจม") };
// Everything the build has that the figures leave out, the lines that may matter for damage first
function drawUncounted() {
  const { unread = [], conditional = [] } = base.uncounted || {};
  if (!unread.length && !conditional.length) return null;
  const strong = unread.filter((x) => x.damage), rest = unread.filter((x) => !x.damage);
  const group = (title, list) => list.length ? [el("h3", {}, `${title} (${list.length})`), el("ul", {}, list.map((x) => el("li", {},
    el("span", { className: "from" }, `${pick(KINDS[x.kind]) || x.kind}: ${x.source}`), " ", x.text)))] : [];
  const wasOpen = $("notes").querySelector("details.missing")?.open || false;
  return el("details", { className: "about missing", open: wasOpen },
    el("summary", {}, tr(
      `Not counted: ${unread.length + conditional.length}${strong.length ? `, ${strong.length} may affect damage` : ""}`,
      `ส่วนที่ไม่ได้นับ ${unread.length + conditional.length} รายการ${strong.length ? ` อาจกระทบดาเมจ ${strong.length}` : ""}`)),
    group(tr("May affect damage, but PoB cannot read it", "อาจกระทบดาเมจ แต่ PoB อ่านไม่ออก"), strong),
    group(tr("Condition not met, so not counted", "ยังไม่เข้าเงื่อนไข จึงไม่ถูกนับ"), conditional),
    group(tr("Other lines PoB cannot read", "เรื่องอื่นที่ PoB อ่านไม่ออก"), rest),
    el("p", {}, tr("This list is for the imported build, without the changes you are trying. It is sorted by the words in each line, so it may miss some.",
      "รายการนี้มาจากบิลด์ที่นำเข้า ยังไม่รวมสิ่งที่กำลังลองเปลี่ยน และแยกกลุ่มจากคำในข้อความ จึงอาจมีตกหล่น")));
}

function drawChanges() {
  const rows = describeChanges(), box = $("changes");
  if (!rows.length) {
    box.replaceChildren(el("p", {}, tr("Click a rune, support or item to try a change, and see here what goes up and what goes down.", "กดรูน ซัพพอร์ต หรือไอเทมเพื่อลองเปลี่ยน แล้วตรงนี้จะเทียบให้ว่าอะไรเพิ่มอะไรลด")));
    return;
  }
  box.replaceChildren(
    el("div", { className: "changes-head" }, el("h2", {}, tr("Trying", "กำลังลอง")),
      el("button", { type: "button", className: "quiet", on: ["click", () => { changes = emptyChanges(); changed(); }] }, tr("Clear all", "ล้างทั้งหมด"))),
    el("ul", {}, rows.map(([text, undo]) => el("li", {}, el("span", {}, text),
      el("button", { type: "button", className: "quiet", on: ["click", () => { undo(); changed(); }] }, tr("Undo", "ย้อน"))))));
}

const STAT_GROUPS = [
  [both("Defence", "ป้องกัน"), [["Life", "Life"], ["Energy Shield", "EnergyShield"], ["EHP", "TotalEHP"], ["Armour", "Armour"], [both("Physical reduction", "ลดดาเมจกายภาพ"), "PhysicalDamageReduction", { unit: "%" }],
    ["Evasion", "Evasion"], [both("Evade chance", "โอกาสหลบ"), "EvadeChance", { unit: "%" }], ["Block", "BlockChance", { unit: "%" }], [both("Spell block", "Block สเปลล์"), "SpellBlockChance", { unit: "%" }]]],
  [both("Resistances", "ความต้านทาน"), [["Fire", "FireResist", { unit: "%", over: "FireResistOverCap" }], ["Cold", "ColdResist", { unit: "%", over: "ColdResistOverCap" }],
    ["Lightning", "LightningResist", { unit: "%", over: "LightningResistOverCap" }], ["Chaos", "ChaosResist", { unit: "%", over: "ChaosResistOverCap" }]]],
  [both("Largest hit survived", "รับดาเมจได้สูงสุดต่อครั้ง"), [["Physical", "PhysicalMaximumHitTaken"], ["Fire", "FireMaximumHitTaken"], ["Cold", "ColdMaximumHitTaken"],
    ["Lightning", "LightningMaximumHitTaken"], ["Chaos", "ChaosMaximumHitTaken"]]],
  [both("Resources", "ทรัพยากร"), [[both("Life regen per second", "Life regen/วินาที"), "LifeRegenRecovery", { digits: 1 }], ["Mana", "Mana"], [both("Mana regen per second", "Mana regen/วินาที"), "ManaRegenRecovery", { digits: 1 }],
    [both("Spirit left", "Spirit เหลือ"), "SpiritUnreserved", { of: "Spirit" }], [both("Maximum Rage", "Rage สูงสุด"), "MaximumRage"], [both("Movement speed", "ความเร็วเคลื่อนที่"), "EffectiveMovementSpeedMod", { scale: 100, unit: "%" }]]],
  [both("Attributes (have / need)", "Attribute (มี / ต้องใช้)"), [["Strength", "Str", { of: "ReqStr", need: true }], ["Dexterity", "Dex", { of: "ReqDex", need: true }], ["Intelligence", "Int", { of: "ReqInt", need: true }]]],
];
const HIDE_WHEN_ZERO = new Set(["EnergyShield", "Evasion", "EvadeChance", "BlockChance", "SpellBlockChance", "MaximumRage"]);

function drawStats() {
  const two = hasTwoSets(), sets = two ? ["ws1", "ws2"] : ["ws1"], now = after ? after.state : base.state;
  const tables = STAT_GROUPS.map(([title, rows]) => {
    const body = rows.filter(([, key]) => !HIDE_WHEN_ZERO.has(key) || sets.some((s) => base.state[s][key] || now[s][key])).map(([label, key, opt = {}]) => el("tr", {},
      el("th", { scope: "row" }, pick(label)), sets.map((set) => {
        const scale = opt.scale || 1, value = now[set][key] * scale, before = base.state[set][key] * scale;
        const bad = (opt.need && value < now[set][opt.of]) || (key === "SpiritUnreserved" && value < 0);
        return el("td", { className: bad ? "bad" : "" }, num(value, opt.digits).replace("-", "−") + (opt.unit || ""),
          opt.of ? el("span", { className: "extra" }, ` / ${num(now[set][opt.of])}`) : null,
          opt.over && now[set][opt.over] > 0 ? el("span", { className: "extra" }, ` ${tr("over by", "เกิน")} ${num(now[set][opt.over])}`) : null,
          delta(before, value, { digits: opt.digits || 0, unit: opt.unit || "" }));
      })));
    return el("table", {}, el("caption", {}, pick(title)),
      two && el("thead", {}, el("tr", {}, el("th", {}), el("th", { scope: "col" }, tr("Set 1", "ชุด 1")), el("th", { scope: "col" }, tr("Set 2", "ชุด 2")))), el("tbody", {}, body));
  });
  $("stats").replaceChildren(...tables);
}

function drawParts() { drawItems(); drawSkills(); }

function modList(lines) {
  return el("ul", { className: "mods" }, lines.map((m) => el("li", { className: m.counted ? "" : "ignored" }, m.text)));
}

function drawItems() {
  $("items").replaceChildren(...base.items.map((item) => {
    const slot = item.slotName, pasted = changes.items[slot], runes = changes.runes[slot] || item.runes;
    const lines = [...item.enchants, ...item.implicits, ...item.explicits];
    const sockets = pasted ? [] : runes.map((name, i) => {
      const rune = item.validRunes.find((r) => r.name === name);
      return el("button", {
        type: "button", className: `pick${name !== item.runes[i] ? " changed" : ""}${name === NONE ? " empty" : ""}`,
        on: ["click", () => pickRune(item, i)],
      }, runeLabel(name), rune && el("small", {}, rune.lines.join(", ")));
    });
    return el("article", { className: `card${pasted || changes.runes[slot] ? " edited" : ""}` },
      el("div", { className: "card-head" },
        el("div", {}, el("div", { className: "slot" }, slotLabel(slot)),
          el("h3", { className: pasted ? "" : `r-${item.rarity.toLowerCase()}` }, pasted ? itemTitle(pasted) : item.name),
          !pasted && el("div", { className: "base" }, [item.baseName !== item.name && item.baseName, item.quality ? `${tr("Quality", "คุณภาพ")} ${item.quality}%` : "", item.corrupted && "Corrupted"].filter(Boolean).join(", "))),
        pasted ? el("button", { type: "button", className: "quiet", on: ["click", () => { delete changes.items[slot]; changed(); }] }, tr("Undo", "ย้อน"))
          : el("button", { type: "button", className: "quiet", on: ["click", () => openPaste(slot)] }, tr("Try another", "ลองชิ้นอื่น"))),
      pasted ? el("p", { className: "base" }, `${tr("Instead of", "แทน")} ${item.name}`) : lines.length > 0 && modList(lines),
      sockets.length > 0 && el("div", { className: "sockets" }, sockets));
  }));
}

function skillNumbers(skill, now) {
  const read = (s) => ({
    hit: s.MergedAverageHit || s.AverageHit || s.AverageDamage || 0, dps: s.MergedTotalDPS || s.TotalDPS || 0,
    dot: (s.Minion || {}).CombinedDPS || s.IgniteDPS || s.TotalDotDPS || 0, area: s.AreaOfEffectRadiusMetres || 0, cooldown: s.Cooldown || 0,
    duration: s.EffectiveIgniteDuration || s.IgniteDuration || 0,
  });
  const columns = [[tr("Damage per hit", "ดาเมจต่อครั้ง"), "hit", 0, 1], ["DPS", "dps", 0, 1], [tr("Average Ignite/DoT/minion DPS", "Ignite/DoT/มินเนียน DPS เฉลี่ย"), "dot", 0, 1], [tr("Radius (m)", "รัศมี (ม.)"), "area", 1, 1],
    [tr("Cooldown (s)", "คูลดาวน์ (วิ)"), "cooldown", 2, -1], [tr("Ignite lasts (s)", "ติดไฟนาน (วิ)"), "duration", 1, 0]];
  const rows = skill.statSets.map((s, i) => [s.label, read(s), read(now.statSets[i] || s)]);
  const used = columns.filter(([, key]) => rows.some(([, b, n]) => b[key] || n[key]));
  if (!used.length) return null;
  return el("div", { className: "scroll" }, el("table", { className: "numbers" },
    el("thead", {}, el("tr", {}, el("th", {}), used.map(([label]) => el("th", { scope: "col" }, label)))),
    el("tbody", {}, rows.map(([label, b, n]) => el("tr", {}, el("td", {}, label),
      used.map(([, key, digits, better]) => el("td", {}, n[key] ? num(n[key], digits) : "–", delta(b[key], n[key], { digits, better }))))))));
}

// Figures the player can look up in the game itself; the engine gives them for the imported build only
function inGameNumbers(skill) {
  const rows = skill.statSets.filter((s) => s.Hideout).map(({ label, Hideout: h }) => [label,
    [[tr("Damage", "ดาเมจ"), h.MaxHit, `${num(h.MinHit)}–${num(h.MaxHit)}`], [tr("Ignite per second", "Ignite ต่อวินาที"), h.IgniteDPS], [tr("Damage over time per second", "ดาเมจต่อเนื่องต่อวินาที"), h.DotDPS]].filter(([, value]) => value > 0)]);
  if (!rows.length || after) return null;
  return el("div", { className: "ingame" }, tr("Compare these with the skill window in the game, standing in your hideout without Rage", "ค่าที่เทียบกับหน้าต่างสกิลในเกมได้ ตอนยืนใน hideout และไม่มี Rage"),
    rows.map(([label, values]) => el("div", {}, `${label}: `, values.flatMap(([name, value, text], i) => [i ? ", " : "", `${name} `, el("b", {}, text || num(value))]))));
}

function numberField(label, value, min, max, onChange) {
  const input = el("input", { type: "number", min, max, value, inputMode: "numeric" });
  input.addEventListener("change", () => {
    const next = Math.min(max, Math.max(min, Math.round(Number(input.value)) || min));
    input.value = next;
    if (next !== value) onChange(next);
  });
  return el("label", {}, label, input);
}

function drawSkills() {
  const best = base.state.primaryMetric || {};
  const rank = (s) => (s.groupIndex === best.setupGroupIndex ? 0 : s.groupIndex === best.detonatorGroupIndex ? 1 : s.isDefault ? 3 : 2);
  const list = [...base.state.skills].sort((a, b) => rank(a) - rank(b) || a.groupIndex - b.groupIndex);
  $("skills").replaceChildren(...list.map((skill) => {
    const edit = gemEdit(skill), gem = mainGem(skill), original = supportsOf(skill);
    const now = (after && after.state.skills.find((s) => s.groupIndex === skill.groupIndex)) || skill;
    const chip = (name, changedNow, open) => el("button", {
      type: "button", className: `pick c${(base.supportInfo[name] || {}).color || 0}${changedNow ? " changed" : ""}${name ? "" : " empty"}`,
      title: (base.supportInfo[name] || {}).text || "", on: ["click", open],
    }, name || tr("Removed", "ถอดออกแล้ว"));
    const chips = edit.supports.map((name, i) => chip(name, name !== original[i], () => pickSupport(skill, "supports", i)));
    chips.push(...edit.added.map((name, i) => chip(name, true, () => pickSupport(skill, "added", i))));
    const count = edit.supports.filter(Boolean).length + edit.added.length;
    if (count < MAX_SUPPORTS && gem) chips.push(el("button", { type: "button", className: "pick empty", on: ["click", () => pickSupport(skill, "added", edit.added.length)] }, tr("Add support", "เพิ่มซัพพอร์ต")));
    const corrupt = el("select", {}, [-1, 0, 1].map((v) => el("option", { value: v, selected: v === edit.corruptLevel }, v ? signed(v) : "0")));
    corrupt.addEventListener("change", () => setGem(skill, { corruptLevel: Number(corrupt.value) }));
    return el("article", { className: `card${changes.gems[skill.groupIndex] ? " edited" : ""}` },
      el("h3", {}, skill.skillName),
      el("div", { className: "base" }, [`${tr("Total level", "เลเวลรวม")} ${now.effectiveLevel}`, hasTwoSets() && (skill.weaponSetLabel === "Both" ? tr("Both weapon sets", "ใช้ได้ทั้งสองชุด") : skill.weaponSetLabel.replace("Set", tr("Set", "ชุด")))].filter(Boolean).join(", ")),
      gem && el("div", { className: "gem-form" },
        numberField(tr("Gem level", "เลเวลเจม"), edit.level, 1, 40, (level) => setGem(skill, { level })),
        el("label", {}, tr("Corrupted level", "ผล corrupt"), corrupt),
        numberField(tr("Quality %", "คุณภาพ %"), edit.quality, 0, 40, (quality) => setGem(skill, { quality }))),
      el("div", { className: "supports" }, chips), skillNumbers(skill, now), inGameNumbers(skill));
  }));
}

/* ---------- dialogs ---------- */
function openPicker(title, options, choose) {
  const search = $("picker-search"), list = $("picker-list");
  $("picker-title").textContent = title;
  search.value = "";
  const show = () => {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const found = options.filter((o) => words.every((w) => `${o.name} ${o.text || ""}`.toLowerCase().includes(w)));
    list.replaceChildren(...found.map((o) => el("button", {
      type: "button", className: `pick c${o.color || 0}${o.current ? " changed" : ""}`, disabled: Boolean(o.blocked),
      on: ["click", () => { $("picker").close(); choose(o.value); }],
    }, o.name, (o.text || o.blocked) && el("small", {}, [o.blocked, o.text].filter(Boolean).join(" · ")))));
    if (!found.length) list.replaceChildren(el("p", {}, tr("No name or effect matches", "ไม่เจอชื่อหรือผลที่ตรงกัน")));
    list.scrollTop = 0;
  };
  search.oninput = show;
  show();
  $("picker").showModal();
  search.focus();
}

function pickRune(item, socket) {
  const current = (changes.runes[item.slotName] || item.runes)[socket];
  const options = item.validRunes.map((r) => ({ name: r.name, value: r.name, text: r.lines.join(", ") + (r.limit ? ` (${tr("limit", "ใส่ได้")} ${r.limit})` : ""), current: r.name === current }));
  options.unshift({ name: tr("Empty socket", "ช่องว่าง"), value: NONE, text: tr("No rune", "ไม่ใส่รูน"), current: current === NONE });
  openPicker(`${slotLabel(item.slotName)}, ${tr("socket", "ช่องที่")} ${socket + 1}`, options, (name) => setRune(item.slotName, socket, name));
}

function pickSupport(skill, kind, at) {
  const edit = gemEdit(skill), current = edit[kind][at] || null, original = kind === "supports" ? supportsOf(skill)[at] : null;
  const others = [...edit.supports.filter((_, i) => kind !== "supports" || i !== at), ...edit.added.filter((_, i) => kind !== "added" || i !== at)].filter(Boolean);
  const families = new Map(others.flatMap((name) => ((base.supportInfo[name] || {}).families || []).map((f) => [f, name])));
  const names = (base.supportOptions.find((o) => o.groupIndex === skill.groupIndex) || { names: [] }).names;
  const all = [...new Set([original, current, ...names].filter(Boolean))];
  const options = all.map((name) => {
    const info = base.supportInfo[name] || {};
    const clash = others.includes(name) ? name : (info.families || []).map((f) => families.get(f)).find(Boolean);
    return { name, value: name, text: info.text, color: info.color, current: name === current, blocked: clash === name ? tr("Already used", "มีอยู่แล้ว") : clash ? tr(`Cannot be used with ${clash}`, `ใส่คู่กับ ${clash} ไม่ได้`) : "" };
  }).sort((a, b) => Boolean(a.blocked) - Boolean(b.blocked));
  if (current) options.unshift({ name: tr("Remove", "ถอดออก"), value: null, text: "" });
  openPicker(tr(`Supports for ${skill.skillName}`, `ซัพพอร์ตของ ${skill.skillName}`), options, (name) => {
    const list = [...edit[kind]];
    if (kind === "added" && name === null) list.splice(at, 1); else list[at] = name;
    setGem(skill, { [kind]: list });
  });
}

function openPaste(slot) {
  $("paste-title").textContent = tr(`Try another item: ${slotLabel(slot)}`, `ลองใส่ชิ้นอื่นที่${slotLabel(slot)}`);
  $("paste-text").value = "";
  $("paste-form").onsubmit = (event) => {
    event.preventDefault();
    const text = $("paste-text").value.trim();
    if (!text) return;
    delete changes.runes[slot];
    changes.items[slot] = text;
    $("paste").close();
    changed();
  };
  $("paste").showModal();
}

/* ---------- start ---------- */
// index.html holds the English text and its Thai version in data-th, data-th-placeholder, data-th-aria-label and data-th-title
function applyLanguage() {
  document.documentElement.lang = lang;
  for (const node of document.querySelectorAll("[data-th]")) {
    node.dataset.en = node.dataset.en || node.textContent;
    node.textContent = node.dataset[lang];
  }
  for (const [name, key] of [["placeholder", "Placeholder"], ["aria-label", "AriaLabel"], ["title", "Title"]]) {
    for (const node of document.querySelectorAll(`[data-th-${name}]`)) {
      node.dataset[`en${key}`] = node.dataset[`en${key}`] || node.getAttribute(name);
      node.setAttribute(name, node.dataset[`${lang}${key}`]);
    }
  }
  for (const button of document.querySelectorAll("[data-lang]")) button.setAttribute("aria-pressed", String(button.dataset.lang === lang));
  $("status").textContent = pick(lastStatus);
  if (base) draw();
}
for (const button of document.querySelectorAll("[data-lang]")) {
  button.addEventListener("click", () => {
    lang = button.dataset.lang;
    try { localStorage.setItem("lang", lang); } catch { /* only for this visit */ }
    applyLanguage();
  });
}
applyLanguage();
$("import").addEventListener("submit", (event) => { event.preventDefault(); load($("source").value.trim()); });
$("source").addEventListener("paste", () => setTimeout(() => load($("source").value.trim())));
$("again").addEventListener("click", () => {
  run++; clearTimeout(timer); say("");
  $("import").hidden = false; $("view").hidden = true; $("again").hidden = true;
  document.body.classList.remove("loaded");
  base = null; $("who").textContent = ""; $("source").value = ""; $("source").focus();
});
for (const name of ["items", "skills"]) {
  $(`tab-${name}`).addEventListener("click", () => {
    for (const other of ["items", "skills"]) {
      $(other).hidden = other !== name;
      $(`tab-${other}`).setAttribute("aria-selected", String(other === name));
    }
  });
}
for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", () => button.closest("dialog").close());
try {
  const last = localStorage.getItem("pob-source");
  if (last) { $("source").value = last; load(last); }
} catch { /* start with an empty box */ }
