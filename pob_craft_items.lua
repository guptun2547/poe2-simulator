-- Headless Path of Building (PoE2 1.0.1) crafting outlook
-- For every item with an open modifier: equip it with each modifier one more craft could add and report the change.
-- PoB knows which modifiers an item can roll (base, item level, group) but not how likely they are.
-- Run like pob_eval_items.lua: luajit pob_craft_items.lua <xml_path> <items_json> <out_json> [options_json]

local xmlPath, itemsPath, outPath, optionsPath = arg and arg[1], arg and arg[2], arg and arg[3], arg and arg[4]
if not xmlPath or not itemsPath or not outPath then
	io.stderr:write("Usage: luajit pob_craft_items.lua <xml_path> <items_json> <out_json> [options_json]\n")
	os.exit(1)
end

local scriptDir = (arg[0] and arg[0]:match("^(.*)[/\\][^/\\]+$")) or "../../.."
local dkjson = require("dkjson")
if jit then jit.off() end
dofile("HeadlessWrapper.lua")
local core = dofile(scriptDir .. "/pob_core.lua")

local options = optionsPath and dkjson.decode(core.readFile(optionsPath) or "") or {}
core.initBuild(core.readFile(xmlPath), options)
core.applyProfile(options)
local baseState = core.evaluateBuildState(options)
local pm = baseState.primaryMetric or {}
local basePM = pm.value or 0
local function minEHP(st) return math.min(st.ws1 and st.ws1.TotalEHP or 1, st.ws2 and st.ws2.TotalEHP or 1) end
local baseEHP = minEHP(baseState)

local groupSet, evalGroups = {}, {}
for _, idx in ipairs({ pm.setupGroupIndex or false, pm.detonatorGroupIndex or false, baseState.bestSkillGroupIndex or false }) do
	if idx and not groupSet[idx] then
		groupSet[idx] = true
		table.insert(evalGroups, idx)
	end
end

-- Modifiers one more craft could add: open side, high enough item level, rollable on this base, group not on the item yet.
-- One entry per group with its middle tier; `floor` is the lowest modifier level the currency adds.
local function rollable(item, entry, floor)
	local present, blocked, groups = {}, {}, {}
	for _, hash in ipairs(entry.present or {}) do present[tostring(hash)] = true end
	local function spawns(mod) return (mod.type == "Prefix" or mod.type == "Suffix") and item:GetModSpawnWeight(mod) > 0 end
	for _, mod in pairs(item.affixes or {}) do
		if spawns(mod) and mod.tradeHashes and next(mod.tradeHashes) then
			local all = true
			for hash in pairs(mod.tradeHashes) do all = all and present[tostring(hash)] or false end
			if all then blocked[mod.group] = true end
		end
	end
	for id, mod in pairs(item.affixes or {}) do
		if spawns(mod) and (entry.open[mod.type] or 0) > 0 and mod.level <= (entry.ilvl or 0) and not blocked[mod.group] then
			groups[mod.group] = groups[mod.group] or {}
			table.insert(groups[mod.group], { id = id, mod = mod })
		end
	end
	local out = {}
	for group, tiers in pairs(groups) do
		table.sort(tiers, function(a, b)
			if a.mod.level ~= b.mod.level then return a.mod.level < b.mod.level end
			return a.id < b.id
		end)
		local high = {}
		for _, t in ipairs(tiers) do
			if t.mod.level >= floor then table.insert(high, t) end
		end
		if #high == 0 then high = { tiers[#tiers] } end -- a group without tiers above the floor keeps its best one
		table.insert(out, { group = group, mod = high[math.ceil(#high / 2)].mod })
	end
	table.sort(out, function(a, b) return a.group < b.group end)
	return out
end

-- Equip an item (with other runes when given) and measure it; the build is put back afterwards
local function measure(entry, slot, rawText, runes)
	local origId = slot.selItemId
	local log = core.applyMutations({
		replaceItems = { { slotName = entry.slotName, rawText = rawText, preserveRunes = true, preserveAnoint = true } },
		setRunes = runes and { { slotName = entry.slotName, runes = runes } } or nil,
	})
	local item = slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
	local ok, st
	if #log.errors == 0 and item and item.base then
		ok, st = pcall(core.evaluateBuildState, { baseState = baseState, fast = true, skillGroupIndices = evalGroups, metricRef = baseState.primaryMetric })
	end
	slot:SetSelItemId(origId)
	build.itemsTab:PopulateSlots()
	build.itemsTab:UpdateSockets()
	if not ok then return nil, tostring(st or table.concat(log.errors, "; ")) end
	local hazards = {}
	for _, h in ipairs(st.hazards or {}) do table.insert(hazards, h.code) end
	return {
		dPrimaryMetric = core.roundNum(core.pctDelta(st.primaryMetric and st.primaryMetric.value or 0, basePM), 2),
		dTotalEHP = core.roundNum(core.pctDelta(minEHP(st), baseEHP), 2),
		breaks = st.breaks or {}, hazards = hazards,
	}, item
end

-- Runes that give back what the item lacks: every way to replace some of its runes, fewest changes first
local BROKEN = { Str = "strength", Dex = "dexterity", Int = "intelligence", FireRes = "fire", ColdRes = "cold", LightRes = "lightning" }
local function repair(entry, slot, row, now, item)
	local n = #(item.sockets or {})
	if n == 0 or n > 3 then return end
	local available, wanted, seen = core.repairRunes(item, build.characterLevel or 100), {}, {}
	for _, text in ipairs(now.breaks) do
		local stat = BROKEN[text:match("%] (%a+)") or ""]
		if not stat or not available[stat] then return end
		if not seen[stat] then
			seen[stat] = true
			table.insert(wanted, available[stat].name)
		end
	end
	if #wanted == 0 or #wanted > n then return end
	table.sort(wanted)
	local plans = {}
	local function fill(pos, runes, changed, used)
		if pos > n then
			local all = true
			for _, name in ipairs(wanted) do all = all and used[name] or false end
			if all then table.insert(plans, { runes = { unpack(runes) }, changed = changed }) end
			return
		end
		runes[pos] = item.runes and item.runes[pos] or "None"
		fill(pos + 1, runes, changed, used)
		for _, name in ipairs(wanted) do
			local before = used[name]
			runes[pos], used[name] = name, true
			fill(pos + 1, runes, changed + (item.runes and item.runes[pos] == name and 0 or 1), used)
			used[name] = before
		end
	end
	fill(1, {}, 0, {})
	table.sort(plans, function(a, b)
		if a.changed ~= b.changed then return a.changed < b.changed end
		return table.concat(a.runes, "|") < table.concat(b.runes, "|")
	end)
	local found, foundChanges
	for _, plan in ipairs(plans) do
		if foundChanges and plan.changed > foundChanges then break end
		local after = measure(entry, slot, entry.rawText, plan.runes)
		if after and #after.breaks == 0 and (not found or after.dPrimaryMetric + 0.5 * after.dTotalEHP > found.dPrimaryMetric + 0.5 * found.dTotalEHP) then
			found, foundChanges = after, plan.changed
			found.runes, found.before = plan.runes, item.runes
		end
	end
	row.repaired = found
end

local results = {}
for _, entry in ipairs(dkjson.decode(core.readFile(itemsPath)) or {}) do
	local slot = core.resolveSlot(entry.slotName)
	local row = { id = entry.id, slotName = entry.slotName, outcomes = {} }
	local now, item
	if slot then
		now, item = measure(entry, slot, entry.rawText, entry.runes)
	end
	if not now then
		row.error = item or ("Unknown slot: " .. tostring(entry.slotName))
	elseif options.craftMode == "repair" then
		repair(entry, slot, row, now, item)
	else
		row.now = now
		for _, roll in ipairs(rollable(item, entry, options.craftFloor or 35)) do
			local lines = {}
			for i = 1, #roll.mod do table.insert(lines, roll.mod[i]) end
			local after = measure(entry, slot, entry.rawText .. "\n" .. table.concat(lines, "\n"), entry.runes)
			if after then
				after.group, after.side, after.text, after.level = roll.group, roll.mod.type, table.concat(lines, "; "), roll.mod.level
				table.insert(row.outcomes, after)
			end
		end
	end
	table.insert(results, row)
end

local f = assert(io.open(outPath, "w"))
f:write(dkjson.encode(results, { indent = false }))
f:close()
