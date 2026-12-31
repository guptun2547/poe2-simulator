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
let assume = {};      // the fight as the user set it; what is missing keeps the engine's default
let relight = 0;      // seconds between two Ignites, 0 when the fire never goes out

function emptyChanges() { return { runes: {}, items: {}, gems: {} }; }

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
async function ask(path, body) {
  let response;
  try {
    response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new Error("ติดต่อตัวจำลองไม่ได้ เปิด pob_web.py อยู่หรือเปล่า");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "คำนวณไม่สำเร็จ");
  return data;
}
function say(text, isError = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", isError);
}

async function load(text) {
  assume = {}; relight = 0;
  const mine = ++run;
  clearTimeout(timer);
  say("กำลังอ่านบิลด์…");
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
    if (mine === run) say(error.message, true);
  }
}

// The same build and changes in another fight
async function refight(patch) {
  const wanted = { ...assume, ...patch };
  for (const key of Object.keys(wanted)) if (wanted[key] === undefined) delete wanted[key];
  const mine = ++run;
  clearTimeout(timer);
  say("กำลังจำลอง…");
  try {
    const data = await ask("/api/build", { source, assume: wanted });
    if (mine !== run) return;
    assume = wanted; base = data; after = null;
    changed();
  } catch (error) {
    if (mine !== run) return;
    say(error.message, true);
    changed();
  }
}

function changed() {
  drawParts();
  drawChanges();
  clearTimeout(timer);
  const mutations = toMutations();
  const mine = ++run;
  if (!mutations) { after = null; if (!$("status").classList.contains("error")) say(""); draw(); return; }
  say("กำลังจำลอง…");
  timer = setTimeout(async () => {
    try {
      const result = await ask("/api/whatif", { source, mutations, assume });
      if (mine !== run) return;
      if ((result.errors || []).length) {
        throw new Error(`เปลี่ยนแบบนี้ไม่ได้: ${result.errors.map((e) => e.replace(/^Failed to parse item for (.*)$/, (_, slot) => `อ่านข้อความไอเทมที่${slotLabel(slot)}ไม่ออก`)).join(", ")}`);
      }
      after = result;
      say("");
    } catch (error) {
      if (mine !== run) return;
      after = null;
      say(error.message, true);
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
    rows.push([`${slotLabel(slot)}: ใส่ ${itemTitle(text)}`, () => { delete changes.items[slot]; }]);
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
      rows.push([`${skill.skillName}: เลเวล ${label(gem.level, oldCorrupt)} → ${label(edit.level, edit.corruptLevel)}`, put({ level: gem.level, corruptLevel: oldCorrupt })]);
    }
    if (edit.quality !== (gem.quality || 0)) rows.push([`${skill.skillName}: คุณภาพ ${gem.quality || 0}% → ${edit.quality}%`, put({ quality: gem.quality || 0 })]);
    supportsOf(skill).forEach((from, i) => {
      if (edit.supports[i] === from) return;
      const back = [...edit.supports]; back[i] = from;
      rows.push([`${skill.skillName}: ${from} → ${edit.supports[i] || "ถอดออก"}`, put({ supports: back })]);
    });
    edit.added.forEach((name) => rows.push([`${skill.skillName}: เพิ่ม ${name}`, put({ added: edit.added.filter((n) => n !== name) })]));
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
  "Weapon 1": "อาวุธชุด 1", "Weapon 2": "มือรองชุด 1", "Weapon 1 Swap": "อาวุธชุด 2", "Weapon 2 Swap": "มือรองชุด 2",
  Helmet: "หมวก", "Body Armour": "เกราะ", Gloves: "ถุงมือ", Boots: "รองเท้า", Amulet: "สร้อย", Belt: "เข็มขัด",
};
function slotLabel(slot) {
  return SLOTS[slot] || slot.replace(/^Ring /, "แหวน ").replace(/^Flask /, "ขวด ").replace(/^Charm /, "Charm ").replace(/^Jewel .*/, "Jewel");
}
const runeLabel = (name) => (!name || name === NONE ? "ช่องว่าง" : name);
function itemTitle(text) {
  const lines = text.split(/\r?\n/).map((l) => l.trim());
  const at = lines.findIndex((l) => l.startsWith("Rarity:"));
  return (at >= 0 && lines[at + 1]) || "ไอเทมที่แปะ";
}
const hasTwoSets = () => base.items.some((i) => /Swap$/.test(i.slotName));
const weaponName = (slot) => { const item = base.items.find((i) => i.slotName === slot); return item ? item.name : ""; };
// What the main figure is called, and what it counts
const METRICS = {
  ComboIgniteDPS: ["Ignite ต่อวินาที", "ดาเมจต่อวินาทีของไฟก้อนเดียวตอนกำลังไหม้ รวมน้ำมันกับกระสุนที่จุดไฟแล้ว ไม่ใช่ค่าเฉลี่ยทั้งไฟต์"],
  FullDPS: ["DPS รวมทุกสกิล", "รวมทุกสกิลที่ติ๊ก Include in Full DPS ไว้ใน PoB โดยถือว่าใช้ทุกสกิลไปพร้อมกัน"],
  MinionCombinedDPS: ["DPS มินเนียน", "มินเนียนทุกตัวตีเป้าเดียวกันตลอดเวลา"],
  WithIgniteDPS: ["DPS รวม Ignite", "ดาเมจจากการตีบวก Ignite โดยใช้สกิลนี้ไม่หยุด"],
  WithPoisonDPS: ["DPS รวมพิษ", "ดาเมจจากการตีบวกพิษ โดยใช้สกิลนี้ไม่หยุด"],
  WithBleedDPS: ["DPS รวม Bleed", "ดาเมจจากการตีบวก Bleed โดยใช้สกิลนี้ไม่หยุด"],
  TotalDotDPS: ["DPS ดาเมจต่อเนื่อง", "ดาเมจต่อเนื่องตอนที่ผลของสกิลยังติดอยู่บนศัตรู"],
  MergedTotalDPS: ["DPS รวมเศษกระสุน", "ดาเมจจากการตีเมื่อเศษกระสุนรวมเป็นการโดนครั้งเดียว โดยใช้สกิลนี้ไม่หยุด"],
  CombinedDPS: ["DPS", "ดาเมจจากการตีและผลต่อเนื่องของสกิลหลัก โดยใช้สกิลนี้ไม่หยุด"],
  TotalDPS: ["DPS จากการตี", "ดาเมจจากการตีของสกิลหลัก โดยใช้สกิลนี้ไม่หยุด"],
};
const ENEMIES = { Neutral: "ไม่หักค่าศัตรู (ใช้เทียบบิลด์)", None: "มอนสเตอร์ทั่วไป", Boss: "บอสแมพ", Pinnacle: "บอส Pinnacle", Uber: "บอส Uber" };
const comboOf = (state) => ((state || {}).combos || [])[0];
const isCombo = () => (base.state.primaryMetric || {}).name === "ComboIgniteDPS" && Boolean(comboOf(base.state));

/* ---------- drawing ---------- */
function draw() { drawHead(); drawFight(); drawNotes(); drawChanges(); drawStats(); drawParts(); }

// "Snipe: Icy Blast": a skill can have several parts and the figure counts only one of them
function mainSource(pm) {
  const skill = pm.statSetIndex && skillOf(pm.groupIndex);
  const part = skill && skill.statSets.length > 1 && skill.statSets.find((s) => s.statSetIndex === pm.statSetIndex);
  return part ? `${pm.skillName}: ${part.label}` : pm.skillName;
}

function drawHead() {
  const c = base.state.character;
  $("who").textContent = `${c.ascendClassName && c.ascendClassName !== "None" ? c.ascendClassName : c.className} เลเวล ${c.level}, ${c.allocatedNodes} passive`;
  const pm = base.state.primaryMetric || {}, now = after ? after.state : base.state;
  const two = hasTwoSets();
  const figures = [];
  const add = (name, before, value, options, sub) => figures.push(el("div", { className: "figure" },
    el("div", { className: "name" }, name),
    el("div", { className: "value" }, `${options.signed && value > 0 ? "+" : ""}${num(value, options.digits)}${options.unit || ""}`.replace("-", "−")),
    delta(before, value, options), sub && el("div", { className: "sub" }, sub)));
  add((METRICS[pm.name] || [])[0] || pm.name || "ดาเมจ", pm.value, after ? after.primaryMetric.value : pm.value, { percent: true }, mainSource(pm));
  if (isCombo()) {
    const c1 = comboOf(base.state), c2 = comboOf(now) || c1;
    const average = (c) => c.ComboIgniteDPS * Math.min(1, c.EffectiveIgniteDuration / relight);
    if (relight) add("เฉลี่ยต่อวินาที", average(c1), average(c2), { percent: true }, `จุดไฟทุก ${num(relight, 1)} วิ ไฟอยู่ได้ ${num(c2.EffectiveIgniteDuration, 1)} วิ`);
    else add("รวมต่อการจุดไฟหนึ่งครั้ง", c1.TotalDamagePerIgnite, c2.TotalDamagePerIgnite, { percent: true }, `ถ้าไหม้ครบ ${num(c2.EffectiveIgniteDuration, 1)} วิ`);
  }
  const w1 = base.state.ws1, w2 = base.state.ws2, n1 = now.ws1, n2 = now.ws2, main = two ? [w2, n2] : [w1, n1];
  add("EHP", main[0].TotalEHP, main[1].TotalEHP, { percent: true }, two ? weaponName("Weapon 1 Swap") || "ชุด 2" : "");
  add("Life", main[0].Life, main[1].Life, {});
  const regen = { digits: 1, signed: true };
  if (two) {
    add("Life regen ชุด 1", w1.LifeRegenRecovery, n1.LifeRegenRecovery, regen, weaponName("Weapon 1"));
    add("Life regen ชุด 2", w2.LifeRegenRecovery, n2.LifeRegenRecovery, regen, weaponName("Weapon 1 Swap"));
  } else add("Life regen", w1.LifeRegenRecovery, n1.LifeRegenRecovery, regen, "ต่อวินาที");
  add("Chaos res", main[0].ChaosResist, main[1].ChaosResist, { unit: "%" });
  $("headline").replaceChildren(...figures);
}

function drawFight() {
  const fight = base.fight || {}, fields = [], state = base.state;
  const enemy = el("select", {}, Object.entries(ENEMIES).map(([value, label]) => el("option", { value, selected: value === fight.enemy }, label)));
  enemy.addEventListener("change", () => refight({ enemy: enemy.value === "Neutral" ? undefined : enemy.value }));
  fields.push(el("label", {}, "ศัตรู", enemy));
  const most = Math.max(state.ws1.MaximumRage || 0, state.ws2.MaximumRage || 0);
  if (most && fight.rage !== undefined) fields.push(numberField("Rage", Math.min(fight.rage, most), 0, most, (rage) => refight({ rage: rage === most ? undefined : rage })));
  const check = (label, on, change) => {
    const box = el("input", { type: "checkbox", checked: on });
    box.addEventListener("change", () => change(box.checked));
    fields.push(el("label", {}, box, label));
  };
  if (state.skills.some((s) => s.isCurse)) check("ศัตรูติดคำสาป", assume.curses !== false, (on) => refight({ curses: on ? undefined : false }));
  if (fight.burning !== undefined) check("ศัตรูติดไฟอยู่ก่อน", fight.burning, (on) => refight({ burning: on ? undefined : false }));
  if (state.skills.some((s) => s.statSets.some((x) => x.isMerging))) {
    fields.push(numberField("เศษกระสุนโดน %", assume.fragments || 100, 10, 100, (value) => refight({ fragments: value === 100 ? undefined : value })));
  }
  if (isCombo()) {
    const every = el("input", { type: "number", min: 0, max: 60, step: 0.5, value: relight || "", placeholder: "–", inputMode: "decimal" });
    every.addEventListener("change", () => { relight = Math.min(60, Math.max(0, Number(every.value) || 0)); draw(); });
    fields.push(el("label", {}, "จุดไฟใหม่ทุก (วิ)", every));
  }
  $("fight").replaceChildren(el("h2", {}, "สภาพการสู้"), ...fields);
}

function drawNotes() {
  const now = after || base.state, notes = [];
  // "[WS1] Dex 62/82" -> one line for each weapon set
  const short = {};
  for (const text of now.breaks || []) {
    const [, set, rest] = text.match(/^\[(.*?)\] (.*)$/) || [null, "", text];
    if (set === "WS2" && !hasTwoSets()) continue;
    (short[set] = short[set] || []).push(rest.replace(/^(\w+) (-?\d+)\/(\d+)$/, "$1 มี $2 ต้องใช้ $3").replace(/^(Fire|Cold)Res/, "$1 res").replace(/^LightRes/, "Lightning res").replace(/^Spirit (-\d+)$/, "Spirit ขาด ($1)"));
  }
  for (const [set, list] of Object.entries(short)) notes.push(el("p", { className: "note" }, `ค่าไม่พอ${hasTwoSets() ? set.replace("WS", " ชุด ") : ""}: ${list.join(", ")}`));
  for (const h of now.hazards || []) {
    const text = h.code === "BABY_IGNITE_HAZARD" ? `เสี่ยง Baby Ignite: ${h.skillName} โดนศัตรูแล้วมีโอกาสติดไฟเอง ${num(h.igniteChance, 1)}% ซึ่งจะไปแย่ง Ignite หลัก` : h.message;
    notes.push(el("p", { className: "note" }, text));
  }
  for (const text of (after && after.warnings) || []) {
    const over = text.match(/^More runes than the game allows: (.*)/), many = text.match(/^(.*) now has (\d+) supports/), missed = text.match(/that PoB does not count: (.*)/);
    notes.push(el("p", { className: "note" }, over ? `ใส่ซ้ำเกินที่เกมอนุญาต: ${over[1]}` : many ? `${many[1]} มีซัพพอร์ต ${many[2]} ตัว เกมใส่ได้ ${MAX_SUPPORTS}`
      : missed ? `ม็อดที่ไม่ได้ถูกคำนวณ: ${missed[1]}` : text));
  }
  const check = base.initMeta.exportCheck || {};
  if (check.different) {
    notes.push(el("p", { className: "note" }, `ค่า ${check.different} จาก ${check.compared} ตัวไม่ตรงกับที่ PoB บันทึกมา: ${(check.mismatches || []).slice(0, 5).map((m) => `${m.stat} ${num(m.export, 1)} → ${num(m.engine, 1)}`).join(", ")}`));
  }
  const facts = [];
  if (check.compared && !check.different) facts.push(`ค่าทั้ง ${check.compared} ตัวที่ PoB บันทึกมาในโค้ดตรงกับที่คำนวณได้`);
  const metric = METRICS[(base.state.primaryMetric || {}).name];
  if (metric) facts.push(`${metric[0]} คือ${metric[1]}`);
  if ((base.fight || {}).enemy === "Neutral") facts.push("ทุกบิลด์เจอเป้าเดียวกันที่ไม่มีความต้านทาน เกราะ หรือการหลบ และเปิดทุกอย่างของบิลด์เต็มที่ จึงใช้เทียบคร่าว ๆ ข้ามบิลด์ได้");
  else facts.push(`หักความต้านทานของ${ENEMIES[(base.fight || {}).enemy] || "ศัตรู"} แล้ว`);
  const pm = base.state.primaryMetric || {};
  if (mainSource(pm) !== pm.skillName) facts.push(`${pm.skillName} มีหลายส่วน ตัวเลขหลักคือส่วนที่แรงสุดส่วนเดียว ถ้าส่วนนั้นมีเงื่อนไข เช่น ต้องแช่แข็งศัตรูก่อน เลขจะสูงกว่าที่ทำได้ต่อเนื่อง ดูส่วนอื่นได้ในแท็บสกิล`);
  const ticked = (base.profMeta || {}).exportedConditions || [];
  if (ticked.length) facts.push(`เงื่อนไขที่ติ๊กมาจาก PoB และยังมีผล: ${ticked.join(", ")}`);
  if (isCombo()) {
    const c = comboOf(after ? after.state : base.state);
    facts.push(`ส่วนของน้ำมันยังไม่แน่นอน เกมเขียนว่า unscalable แต่ไม่บอกว่าไม่คูณกับอะไร ถ้า Ignite Magnitude ไม่คูณส่วนนี้ ดาเมจจะเหลือ ${num(c.ComboIgniteDPSOilUnscaled)}`);
  }
  const config = (base.profMeta || {}).appliedConfig || {};
  if ((base.fight || {}).rage !== undefined && (base.state.ws1.MaximumRage || base.state.ws2.MaximumRage)) facts.push("Life regen หักเลือดที่สกิลอย่าง Berserk กินตาม Rage ที่ตั้งไว้แล้ว");
  if (config.conditionEnemyInPresence) facts.push("ถือว่าศัตรูอยู่ในระยะ Presence");
  const locks = Object.entries((base.profMeta || {}).appliedSkillLocks || {}).filter(([, l]) => l.set1 !== l.set2);
  if (locks.length) facts.push(`เปิดเฉพาะชุดอาวุธ: ${locks.map(([name, l]) => `${name} (ชุด ${l.set1 ? 1 : 2})`).join(", ")}`);
  facts.push("ม็อดที่ขีดเส้นประใต้คือม็อดที่ PoB ไม่ได้นับ");
  if (base.state.skills.some((s) => s.statSets.some((x) => x.doubleMergingChance > 0))) facts.push("ยกเว้นโอกาส double ของสกิล Merging ซึ่งคิดรวมในดาเมจคอมโบแล้ว");
  const wasOpen = $("notes").querySelector("details")?.open || false;
  notes.push(el("details", { open: wasOpen }, el("summary", {}, "ตัวเลขนี้คิดจากอะไร"), el("ul", {}, facts.map((t) => el("li", {}, t)))));
  $("notes").replaceChildren(...notes);
}

function drawChanges() {
  const rows = describeChanges(), box = $("changes");
  if (!rows.length) {
    box.replaceChildren(el("p", {}, "กดรูน ซัพพอร์ต หรือไอเทมเพื่อลองเปลี่ยน แล้วตรงนี้จะเทียบให้ว่าอะไรเพิ่มอะไรลด"));
    return;
  }
  box.replaceChildren(
    el("div", { className: "changes-head" }, el("h2", {}, "กำลังลอง"),
      el("button", { type: "button", className: "quiet", on: ["click", () => { changes = emptyChanges(); changed(); }] }, "ล้างทั้งหมด")),
    el("ul", {}, rows.map(([text, undo]) => el("li", {}, el("span", {}, text),
      el("button", { type: "button", className: "quiet", on: ["click", () => { undo(); changed(); }] }, "ย้อน")))));
}

const STAT_GROUPS = [
  ["ป้องกัน", [["Life", "Life"], ["Energy Shield", "EnergyShield"], ["EHP", "TotalEHP"], ["Armour", "Armour"], ["ลดดาเมจกายภาพ", "PhysicalDamageReduction", { unit: "%" }],
    ["Evasion", "Evasion"], ["โอกาสหลบ", "EvadeChance", { unit: "%" }], ["Block", "BlockChance", { unit: "%" }], ["Block สเปลล์", "SpellBlockChance", { unit: "%" }]]],
  ["ความต้านทาน", [["Fire", "FireResist", { unit: "%", over: "FireResistOverCap" }], ["Cold", "ColdResist", { unit: "%", over: "ColdResistOverCap" }],
    ["Lightning", "LightningResist", { unit: "%", over: "LightningResistOverCap" }], ["Chaos", "ChaosResist", { unit: "%", over: "ChaosResistOverCap" }]]],
  ["รับดาเมจได้สูงสุดต่อครั้ง", [["Physical", "PhysicalMaximumHitTaken"], ["Fire", "FireMaximumHitTaken"], ["Cold", "ColdMaximumHitTaken"],
    ["Lightning", "LightningMaximumHitTaken"], ["Chaos", "ChaosMaximumHitTaken"]]],
  ["ทรัพยากร", [["Life regen/วินาที", "LifeRegenRecovery", { digits: 1 }], ["Mana", "Mana"], ["Mana regen/วินาที", "ManaRegenRecovery", { digits: 1 }],
    ["Spirit เหลือ", "SpiritUnreserved", { of: "Spirit" }], ["Rage สูงสุด", "MaximumRage"], ["ความเร็วเคลื่อนที่", "EffectiveMovementSpeedMod", { scale: 100, unit: "%" }]]],
  ["Attribute (มี / ต้องใช้)", [["Strength", "Str", { of: "ReqStr", need: true }], ["Dexterity", "Dex", { of: "ReqDex", need: true }], ["Intelligence", "Int", { of: "ReqInt", need: true }]]],
];
const HIDE_WHEN_ZERO = new Set(["EnergyShield", "Evasion", "EvadeChance", "BlockChance", "SpellBlockChance", "MaximumRage"]);

function drawStats() {
  const two = hasTwoSets(), sets = two ? ["ws1", "ws2"] : ["ws1"], now = after ? after.state : base.state;
  const tables = STAT_GROUPS.map(([title, rows]) => {
    const body = rows.filter(([, key]) => !HIDE_WHEN_ZERO.has(key) || sets.some((s) => base.state[s][key] || now[s][key])).map(([label, key, opt = {}]) => el("tr", {},
      el("th", { scope: "row" }, label), sets.map((set) => {
        const scale = opt.scale || 1, value = now[set][key] * scale, before = base.state[set][key] * scale;
        const bad = (opt.need && value < now[set][opt.of]) || (key === "SpiritUnreserved" && value < 0);
        return el("td", { className: bad ? "bad" : "" }, num(value, opt.digits).replace("-", "−") + (opt.unit || ""),
          opt.of ? el("span", { className: "extra" }, ` / ${num(now[set][opt.of])}`) : null,
          opt.over && now[set][opt.over] > 0 ? el("span", { className: "extra" }, ` เกิน ${num(now[set][opt.over])}`) : null,
          delta(before, value, { digits: opt.digits || 0, unit: opt.unit || "" }));
      })));
    return el("table", {}, el("caption", {}, title),
      two && el("thead", {}, el("tr", {}, el("th", {}), el("th", { scope: "col" }, "ชุด 1"), el("th", { scope: "col" }, "ชุด 2"))), el("tbody", {}, body));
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
          !pasted && el("div", { className: "base" }, [item.baseName !== item.name && item.baseName, item.quality ? `คุณภาพ ${item.quality}%` : "", item.corrupted && "Corrupted"].filter(Boolean).join(", "))),
        pasted ? el("button", { type: "button", className: "quiet", on: ["click", () => { delete changes.items[slot]; changed(); }] }, "ย้อน")
          : el("button", { type: "button", className: "quiet", on: ["click", () => openPaste(slot)] }, "ลองชิ้นอื่น")),
      pasted ? el("p", { className: "base" }, `แทน ${item.name}`) : lines.length > 0 && modList(lines),
      sockets.length > 0 && el("div", { className: "sockets" }, sockets));
  }));
}

function skillNumbers(skill, now) {
  const read = (s) => ({
    hit: s.MergedAverageHit || s.AverageHit || s.AverageDamage || 0, dps: s.MergedTotalDPS || s.TotalDPS || 0,
    dot: (s.Minion || {}).CombinedDPS || s.IgniteDPS || s.TotalDotDPS || 0, area: s.AreaOfEffectRadiusMetres || 0, cooldown: s.Cooldown || 0,
    duration: s.EffectiveIgniteDuration || s.IgniteDuration || 0,
  });
  const columns = [["ดาเมจต่อครั้ง", "hit", 0, 1], ["DPS", "dps", 0, 1], ["Ignite/DoT/มินเนียน DPS เฉลี่ย", "dot", 0, 1], ["รัศมี (ม.)", "area", 1, 1], ["คูลดาวน์ (วิ)", "cooldown", 2, -1], ["ติดไฟนาน (วิ)", "duration", 1, 0]];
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
    [["ดาเมจ", h.MaxHit, `${num(h.MinHit)}–${num(h.MaxHit)}`], ["Ignite ต่อวินาที", h.IgniteDPS], ["ดาเมจต่อเนื่องต่อวินาที", h.DotDPS]].filter(([, value]) => value > 0)]);
  if (!rows.length || after) return null;
  return el("div", { className: "ingame" }, "ค่าที่เทียบกับหน้าต่างสกิลในเกมได้ ตอนยืนใน hideout และไม่มี Rage",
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
    }, name || "ถอดออกแล้ว");
    const chips = edit.supports.map((name, i) => chip(name, name !== original[i], () => pickSupport(skill, "supports", i)));
    chips.push(...edit.added.map((name, i) => chip(name, true, () => pickSupport(skill, "added", i))));
    const count = edit.supports.filter(Boolean).length + edit.added.length;
    if (count < MAX_SUPPORTS && gem) chips.push(el("button", { type: "button", className: "pick empty", on: ["click", () => pickSupport(skill, "added", edit.added.length)] }, "เพิ่มซัพพอร์ต"));
    const corrupt = el("select", {}, [-1, 0, 1].map((v) => el("option", { value: v, selected: v === edit.corruptLevel }, v ? signed(v) : "0")));
    corrupt.addEventListener("change", () => setGem(skill, { corruptLevel: Number(corrupt.value) }));
    return el("article", { className: `card${changes.gems[skill.groupIndex] ? " edited" : ""}` },
      el("h3", {}, skill.skillName),
      el("div", { className: "base" }, [`เลเวลรวม ${now.effectiveLevel}`, hasTwoSets() && (skill.weaponSetLabel === "Both" ? "ใช้ได้ทั้งสองชุด" : skill.weaponSetLabel.replace("Set", "ชุด"))].filter(Boolean).join(", ")),
      gem && el("div", { className: "gem-form" },
        numberField("เลเวลเจม", edit.level, 1, 40, (level) => setGem(skill, { level })),
        el("label", {}, "ผล corrupt", corrupt),
        numberField("คุณภาพ %", edit.quality, 0, 40, (quality) => setGem(skill, { quality }))),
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
    if (!found.length) list.replaceChildren(el("p", {}, "ไม่เจอชื่อหรือผลที่ตรงกัน"));
    list.scrollTop = 0;
  };
  search.oninput = show;
  show();
  $("picker").showModal();
  search.focus();
}

function pickRune(item, socket) {
  const current = (changes.runes[item.slotName] || item.runes)[socket];
  const options = item.validRunes.map((r) => ({ name: r.name, value: r.name, text: r.lines.join(", ") + (r.limit ? ` (ใส่ได้ ${r.limit})` : ""), current: r.name === current }));
  options.unshift({ name: "ช่องว่าง", value: NONE, text: "ไม่ใส่รูน", current: current === NONE });
  openPicker(`${slotLabel(item.slotName)} ช่องที่ ${socket + 1}`, options, (name) => setRune(item.slotName, socket, name));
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
    return { name, value: name, text: info.text, color: info.color, current: name === current, blocked: clash === name ? "มีอยู่แล้ว" : clash ? `ใส่คู่กับ ${clash} ไม่ได้` : "" };
  }).sort((a, b) => Boolean(a.blocked) - Boolean(b.blocked));
  if (current) options.unshift({ name: "ถอดออก", value: null, text: "" });
  openPicker(`ซัพพอร์ตของ ${skill.skillName}`, options, (name) => {
    const list = [...edit[kind]];
    if (kind === "added" && name === null) list.splice(at, 1); else list[at] = name;
    setGem(skill, { [kind]: list });
  });
}

function openPaste(slot) {
  $("paste-title").textContent = `ลองใส่ชิ้นอื่นที่${slotLabel(slot)}`;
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
$("import").addEventListener("submit", (event) => { event.preventDefault(); load($("source").value.trim()); });
$("source").addEventListener("paste", () => setTimeout(() => load($("source").value.trim())));
$("again").addEventListener("click", () => {
  run++; clearTimeout(timer); say("");
  $("import").hidden = false; $("view").hidden = true; $("again").hidden = true;
  document.body.classList.remove("loaded");
  $("who").textContent = ""; $("source").value = ""; $("source").focus();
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
