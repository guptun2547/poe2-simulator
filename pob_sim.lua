-- Headless PoE2 1.0.1 Multi-Scenario Simulator, Build Diff & Optimizer (pob_sim.lua)
-- Run from vendor/PathOfBuilding-PoE2/src via:
--   LUA_PATH="../../../shims/?.lua;../runtime/lua/?.lua;../runtime/lua/?/init.lua;./?.lua" \
--   luajit ../../../pob_sim.lua <job_json_path> <out_json_path>

local jobPath = arg and arg[1]
local outJsonPath = arg and arg[2]

if not jobPath or not outJsonPath then
	io.stderr:write("Usage: luajit pob_sim.lua <job_json_path> <out_json_path>\n")
	os.exit(1)
end

local scriptDir = (arg and arg[0] and arg[0]:match("^(.*)[/\\][^/\\]+$")) or "../../.."
local dkjson = require("dkjson")
-- PoB2 calcs make LuaJIT abort traces endlessly; the plain interpreter is ~4-5x faster with identical results.
if jit then jit.off() end
dofile("HeadlessWrapper.lua")
local core = dofile(scriptDir .. "/pob_core.lua")

local job = dkjson.decode(core.readFile(jobPath)) or {}
local cmd = job.command or "summary"

local REGULAR_SLOTS = {
	"Weapon 1", "Weapon 2",
	"Weapon 1 Swap", "Weapon 2 Swap",
	"Helmet", "Body Armour", "Gloves", "Boots",
	"Amulet", "Ring 1", "Ring 2", "Ring 3", "Belt",
	"Flask 1", "Flask 2",
	"Charm 1", "Charm 2", "Charm 3", "Charm 4", "Charm 5", "Charm 6",
}

local function extractCatalystAndAnoint(item)
	if not item then return nil, nil, nil end
	local anoint = nil
	for _, ml in ipairs(item.enchantModLines or {}) do
		local txt = core.stripColors(ml.line or "")
		if txt:match("^Allocates ") then
			anoint = txt:gsub("^Allocates%s+", "")
			break
		end
	end
	return item.catalyst, item.catalystQuality, anoint
end

local function snapshotBuildConfig()
	local items = {}
	for _, slotName in ipairs(REGULAR_SLOTS) do
		local slot = build.itemsTab.slots[slotName]
		local item = slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		local cat, catQ, anoint = extractCatalystAndAnoint(item)
		items[slotName] = {
			slotName = slotName,
			isJewel = false,
			present = item ~= nil,
			itemName = item and (item.name or item.baseName) or nil,
			baseName = item and item.baseName or nil,
			raw = item and item.raw or "",
			runes = item and item.runes or {},
			catalyst = cat,
			catalystQuality = catQ,
			anoint = anoint,
		}
	end
	local jewels = {}
	for _, nodeId in ipairs(build.itemsTab.activeSocketList or {}) do
		local slot = build.itemsTab.sockets[nodeId]
		local item = slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		jewels[tostring(nodeId)] = {
			slotName = "Jewel " .. tostring(nodeId),
			isJewel = true,
			nodeId = nodeId,
			present = item ~= nil,
			itemName = item and (item.name or item.baseName) or nil,
			baseName = item and item.baseName or nil,
			raw = item and item.raw or "",
		}
	end

	local skills = {}
	for gIdx, group in ipairs(build.skillsTab.socketGroupList or {}) do
		if group.gemList and #group.gemList > 0 then
			local ag = core.getGroupPrimaryActiveGem(group)
			local sName = core.getGroupSkillName(group)
			local sups = {}
			for _, g in ipairs(group.gemList) do
				local gGe = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
				if gGe and gGe.support then
					table.insert(sups, {
						name = (g.gemData and g.gemData.name) or g.nameSpec or "?",
						level = g.level or 1,
						corruptLevel = g.corruptLevel or 0,
						quality = g.quality or 0,
						enabled = g.enabled ~= false,
					})
				end
			end
			table.insert(skills, {
				groupIndex = gIdx,
				skillName = sName,
				enabled = group.enabled ~= false,
				set1 = group.set1 ~= false,
				set2 = group.set2 ~= false,
				includeInFullDPS = group.includeInFullDPS == true,
				isDefault = (group.source == "Default Attack"),
				activeGem = ag and {
					name = (ag.gemData and ag.gemData.name) or ag.nameSpec or sName,
					level = ag.level or 1,
					corruptLevel = ag.corruptLevel or 0,
					effectiveLevel = (ag.level or 1) + (ag.corruptLevel or 0),
					quality = ag.quality or 0,
					enabled = ag.enabled ~= false,
				} or nil,
				supports = sups,
			})
		end
	end

	local tree = {}
	for id, node in pairs(build.spec.allocNodes or {}) do
		if node.type ~= "ClassStart" and node.type ~= "AscendClassStart" and not node.ascendancyName then
			tree[tostring(id)] = {
				id = id,
				name = node.dn or tostring(id),
				allocMode = node.allocMode or 0,
			}
		end
	end

	return { items = items, jewels = jewels, skills = skills, tree = tree }
end

local function findSkillRow(state, skillNameOrIdx)
	if not state or not state.skills then return nil end
	for _, s in ipairs(state.skills) do
		if tonumber(skillNameOrIdx) == s.groupIndex or tostring(skillNameOrIdx) == s.skillName then
			return s
		end
	end
	return nil
end

local function extractKeySkillMetrics(state)
	local out = {}
	if not state then return out end
	local seen = {}
	local indices = {}
	if state.primaryMetric and state.primaryMetric.setupGroupIndex then
		table.insert(indices, state.primaryMetric.setupGroupIndex)
	end
	if state.primaryMetric and state.primaryMetric.detonatorGroupIndex then
		table.insert(indices, state.primaryMetric.detonatorGroupIndex)
	end
	if state.bestSkillGroupIndex then
		table.insert(indices, state.bestSkillGroupIndex)
	end
	for _, idx in ipairs(indices) do
		if not seen[idx] then
			seen[idx] = true
			local sr = findSkillRow(state, idx)
			if sr then
				local ss = sr.statSets[2] or sr.statSets[1]
				out[sr.skillName] = {
					effLevel = sr.effectiveLevel,
					aoe = ss and ss.AreaOfEffectRadiusMetres,
					cooldown = ss and ss.Cooldown,
					speed = ss and ss.Speed,
					proj = ss and ss.mergedProjectilesExpected or (ss and ss.ProjectileCount),
					igniteDur = ss and ss.EffectiveIgniteDuration or (ss and ss.IgniteDuration),
					hitAvg = ss and ss.AverageHit,
					igniteDPS = ss and ss.IgniteDPS,
				}
			end
		end
	end
	return out
end

local function summarizeDelta(state, baseState)
	local pm = state.primaryMetric or {}
	local bpm = baseState and baseState.primaryMetric or {}
	local ws1 = state.ws1 or {}
	local ws2 = state.ws2 or {}
	local bws1 = baseState and baseState.ws1 or {}
	local bws2 = baseState and baseState.ws2 or {}
	return {
		primaryMetric = pm,
		dPrimaryMetric = core.roundNum(core.pctDelta(pm.value, bpm.value), 2),
		ws1Life = ws1.Life,
		ws2Life = ws2.Life,
		dLife = core.roundNum((ws2.Life or ws1.Life or 0) - (bws2.Life or bws1.Life or 0), 0),
		ws1EHP = ws1.TotalEHP,
		ws2EHP = ws2.TotalEHP,
		dWs1EHP = core.roundNum(core.pctDelta(ws1.TotalEHP, bws1.TotalEHP), 2),
		dWs2EHP = core.roundNum(core.pctDelta(ws2.TotalEHP, bws2.TotalEHP), 2),
		ws2PhysMaxHit = ws2.PhysicalMaximumHitTaken,
		ws2ChaosMaxHit = ws2.ChaosMaximumHitTaken,
		ws1Regen = ws1.LifeRegenRecovery,
		ws2Regen = ws2.LifeRegenRecovery,
		ws1SpiritFree = ws1.SpiritUnreserved,
		ws2SpiritFree = ws2.SpiritUnreserved,
		minEleOvercap = ws2.minEleOvercap or ws1.minEleOvercap,
		chaosRes = ws2.ChaosResist or ws1.ChaosResist,
		gemColors = state.gemColors,
		combos = state.combos,
		keySkills = extractKeySkillMetrics(state),
		breaks = state.breaks,
		hazards = state.hazards,
		dropInSafe = state.dropInSafe,
	}
end

local function matchSkills(oldSkills, newSkills)
	local matched = {}
	local usedNew = {}
	-- 1. Match non-default skills first by skillName + occurrences in order
	local byNameNew = {}
	for nIdx, ns in ipairs(newSkills) do
		byNameNew[ns.skillName] = byNameNew[ns.skillName] or {}
		table.insert(byNameNew[ns.skillName], nIdx)
	end
	local nameCursor = {}
	for _, os in ipairs(oldSkills) do
		local cands = byNameNew[os.skillName]
		if cands then
			local cur = (nameCursor[os.skillName] or 0) + 1
			nameCursor[os.skillName] = cur
			if cands[cur] then
				local nIdx = cands[cur]
				usedNew[nIdx] = true
				table.insert(matched, { old = os, new = newSkills[nIdx] })
			else
				table.insert(matched, { old = os, new = nil })
			end
		else
			table.insert(matched, { old = os, new = nil })
		end
	end
	for nIdx, ns in ipairs(newSkills) do
		if not usedNew[nIdx] then
			table.insert(matched, { old = nil, new = ns })
		end
	end
	return matched
end

local function diffSupportLists(oldSups, newSups)
	local oldNames, newNames = {}, {}
	local oldMap, newMap = {}, {}
	for _, s in ipairs(oldSups or {}) do
		oldMap[s.name] = (oldMap[s.name] or 0) + 1
		table.insert(oldNames, s.name)
	end
	for _, s in ipairs(newSups or {}) do
		newMap[s.name] = (newMap[s.name] or 0) + 1
		table.insert(newNames, s.name)
	end
	local removed, added = {}, {}
	for _, s in ipairs(oldSups or {}) do
		if (newMap[s.name] or 0) > 0 then
			newMap[s.name] = newMap[s.name] - 1
		else
			table.insert(removed, s.name)
		end
	end
	newMap = {}
	for _, s in ipairs(newSups or {}) do
		newMap[s.name] = (newMap[s.name] or 0) + 1
	end
	local oldMap2 = {}
	for _, s in ipairs(oldSups or {}) do oldMap2[s.name] = (oldMap2[s.name] or 0) + 1 end
	for _, s in ipairs(newSups or {}) do
		if (oldMap2[s.name] or 0) > 0 then
			oldMap2[s.name] = oldMap2[s.name] - 1
		else
			table.insert(added, s.name)
		end
	end
	return removed, added
end

local result = { command = cmd, errors = {} }

if cmd == "summary" then
	local xml = core.readFile(job.xmlPath)
	local initMeta = core.initBuild(xml, job.options)
	local profMeta = core.applyProfile(job.options)
	local state = core.evaluateBuildState(job.options)
	result.initMeta = initMeta
	result.profMeta = profMeta
	result.state = state

elseif cmd == "inspect" then
	-- Everything a user interface needs to show one build and to offer changes that can really be made to it
	local xml = core.readFile(job.xmlPath)
	result.initMeta = core.initBuild(xml, job.options)
	result.profMeta = core.applyProfile(job.options)
	job.options = job.options or {}
	job.options.hideoutPanel = true
	result.state = core.evaluateBuildState(job.options)
	local input = build.configTab.input
	result.fight = { enemy = result.profMeta.target == "neutral" and "Neutral" or input.enemyIsBoss or "Pinnacle", rage = input.multiplierRage, burning = input.conditionEnemyIgnited }

	local function modLines(item, listName)
		local out = {}
		for _, ml in ipairs(item[listName] or {}) do
			if item:CheckModLineVariant(ml) then
				local ok, shown = pcall(itemLib.formatModLine, ml)
				local text = core.stripColors((ok and shown) or ml.line or "")
				if #text > 0 then
					table.insert(out, { text = text, counted = not ml.extra and #(ml.modList or {}) > 0 })
				end
			end
		end
		return out
	end

	result.items = {}
	for _, entry in ipairs(core.collectEquippedSlots()) do
		local item = entry.item
		local _, _, anoint = extractCatalystAndAnoint(item)
		local sockets = math.max(item.itemSocketCount or 0, #(item.runes or {}))
		local row = {
			slotName = entry.slotName, isJewel = entry.isJewel, name = item.title or item.name or item.baseName,
			baseName = item.baseName, rarity = item.rarity, corrupted = item.corrupted and true or false,
			quality = item.quality, anoint = anoint, sockets = sockets, runes = {}, validRunes = {},
			enchants = modLines(item, "enchantModLines"), implicits = modLines(item, "implicitModLines"),
			explicits = modLines(item, "explicitModLines"), runeMods = modLines(item, "runeModLines"),
		}
		for i = 1, sockets do row.runes[i] = item.runes and item.runes[i] or "None" end
		if sockets > 0 and not entry.isJewel then
			for _, rune in ipairs(build.itemsTab:GetValidRunesForItem(item)) do
				-- The same rune does different things in different items, so its text belongs to this slot
				if rune.name ~= "None" then
					table.insert(row.validRunes, { name = rune.name, lines = rune.lines, limit = rune.limit })
				end
			end
			table.sort(row.validRunes, function(x, y) return x.name < y.name end)
		end
		table.insert(result.items, row)
	end

	-- A support offered to many skills is described once
	result.supportOptions, result.supportInfo = {}, {}
	for gIdx, group in ipairs(build.skillsTab.socketGroupList or {}) do
		local active = nil
		local primary = core.getPrimaryGrantedEffect(group, core.getGroupPrimaryActiveGem(group))
		for _, ds in ipairs(group.displaySkillList or {}) do
			if ds.activeEffect and ds.activeEffect.grantedEffect == primary then active = ds break end
		end
		active = active or (group.displaySkillList and group.displaySkillList[group.mainActiveSkill or 1])
		local names = {}
		if active then
			for _, gd in pairs(build.data.gems or {}) do
				local ge = gd.grantedEffect
				if ge and ge.support and not ge.hidden and not ge.fromItem and not ge.fromTree and not gd.uniqueTriggered
					and calcLib.canGrantedEffectSupportActiveSkill(ge, active) then
					table.insert(names, gd.name)
					result.supportInfo[gd.name] = result.supportInfo[gd.name] or {
						color = ge.color, families = ge.gemFamily, text = core.stripColors(ge.description or ""),
					}
				end
			end
			table.sort(names)
		end
		table.insert(result.supportOptions, { groupIndex = gIdx, names = names })
	end

elseif cmd == "profile" then
	-- What a build is made of, in names only, so that many builds can be compared with each other
	local xml = core.readFile(job.xmlPath)
	result.initMeta = core.initBuild(xml, job.options)
	result.profMeta = core.applyProfile(job.options)
	local state = core.evaluateBuildState(job.options)
	local snap = snapshotBuildConfig()
	result.character, result.primaryMetric = state.character, state.primaryMetric
	result.ws1, result.ws2 = state.ws1, state.ws2
	result.skills, result.items, result.notables = {}, {}, {}
	for _, sk in ipairs(snap.skills) do
		if sk.enabled and not sk.isDefault then
			local sups = {}
			for _, sup in ipairs(sk.supports) do
				if sup.enabled then table.insert(sups, sup.name) end
			end
			table.insert(result.skills, { name = sk.skillName, set1 = sk.set1, set2 = sk.set2, supports = sups })
		end
	end
	for _, entry in ipairs(core.collectEquippedSlots()) do
		local item = entry.item
		local _, _, anoint = extractCatalystAndAnoint(item)
		table.insert(result.items, {
			slotName = entry.isJewel and "Jewel" or entry.slotName,
			name = item.name or item.baseName, baseName = item.baseName, rarity = item.rarity, itemType = item.type,
			anoint = anoint, raw = item.rarity == "UNIQUE" and item.raw or nil,
		})
	end
	for id, node in pairs(build.spec.allocNodes or {}) do
		if (node.type == "Notable" or node.type == "Keystone") and not node.isQuestReward then
			table.insert(result.notables, {
				id = id, name = node.dn, kind = node.ascendancyName and "Ascendancy" or node.type, allocMode = node.allocMode or 0,
			})
		end
	end
	table.sort(result.notables, function(x, y) return x.name < y.name end)

elseif cmd == "diff" then
	local oldXml = core.readFile(job.oldXmlPath)
	local newXml = core.readFile(job.newXmlPath)

	local oldInit = core.initBuild(oldXml, job.options)
	local oldProf = core.applyProfile(job.options)
	local oldState = core.evaluateBuildState(job.options)
	local oldSnap = snapshotBuildConfig()

	local newInit = core.initBuild(newXml, job.options)
	local newProf = core.applyProfile(job.options)
	local newState = core.evaluateBuildState(job.options)
	local newSnap = snapshotBuildConfig()
	-- Compare like with like when the two builds would pick different metrics on their own
	local oldPm, newPm = oldState.primaryMetric, newState.primaryMetric
	if oldPm.name ~= newPm.name then
		local sameMetric = core.evaluateBuildState({ metric = oldPm.name })
		if sameMetric.primaryMetric.value > 0 then
			newState = sameMetric
		else
			result.metricMismatch = { old = oldPm.name, new = newPm.name }
		end
	end

	-- Item diffs (regular slots + jewel sockets)
	local itemDiffs = {}
	local jewelDiffs = {}
	for _, slotName in ipairs(REGULAR_SLOTS) do
		local o = oldSnap.items[slotName]
		local n = newSnap.items[slotName]
		if (o and o.raw or "") ~= (n and n.raw or "") then
			table.insert(itemDiffs, {
				slotName = slotName,
				oldName = o and o.itemName or "(Empty)",
				newName = n and n.itemName or "(Empty)",
				oldRaw = o and o.raw or "",
				newRaw = n and n.raw or "",
				oldRunes = o and o.runes or {},
				newRunes = n and n.runes or {},
				oldCatalyst = o and o.catalyst,
				newCatalyst = n and n.catalyst,
				oldCatalystQ = o and o.catalystQuality,
				newCatalystQ = n and n.catalystQuality,
				oldAnoint = o and o.anoint,
				newAnoint = n and n.anoint,
				presentOld = o and o.present or false,
				presentNew = n and n.present or false,
			})
		end
	end

	local allJewelIds = {}
	for k, _ in pairs(oldSnap.jewels) do allJewelIds[k] = true end
	for k, _ in pairs(newSnap.jewels) do allJewelIds[k] = true end
	for k, _ in pairs(allJewelIds) do
		local o = oldSnap.jewels[k]
		local n = newSnap.jewels[k]
		if (o and o.raw or "") ~= (n and n.raw or "") then
			table.insert(jewelDiffs, {
				slotName = "Jewel " .. k,
				nodeId = tonumber(k),
				oldName = o and o.itemName or "(Empty)",
				newName = n and n.itemName or "(Empty)",
				oldRaw = o and o.raw or "",
				newRaw = n and n.raw or "",
				presentOld = o and o.present or false,
				presentNew = n and n.present or false,
			})
		end
	end

	-- Skill diffs
	local skillDiffs = {}
	for _, pair in ipairs(matchSkills(oldSnap.skills, newSnap.skills)) do
		local os, ns = pair.old, pair.new
		if os and ns then
			local remS, addS = diffSupportLists(os.supports, ns.supports)
			local oa, na = os.activeGem, ns.activeGem
			local lvChanged = (oa and oa.effectiveLevel or 0) ~= (na and na.effectiveLevel or 0)
			local qChanged = (oa and oa.quality or 0) ~= (na and na.quality or 0)
			local wsChanged = (os.set1 ~= ns.set1) or (os.set2 ~= ns.set2) or (os.enabled ~= ns.enabled)
			if #remS > 0 or #addS > 0 or lvChanged or qChanged or wsChanged then
				table.insert(skillDiffs, {
					type = "modified",
					skillName = os.skillName,
					oldGroupIndex = os.groupIndex,
					newGroupIndex = ns.groupIndex,
					oldEffLevel = oa and oa.effectiveLevel or 1,
					newEffLevel = na and na.effectiveLevel or 1,
					newLevel = na and na.level or 1,
					newCorruptLevel = na and na.corruptLevel or 0,
					oldQuality = oa and oa.quality or 0,
					newQuality = na and na.quality or 0,
					removedSupports = remS,
					addedSupports = addS,
					newSupports = ns.supports,
					wsChanged = wsChanged,
					oldEnabled = os.enabled,
					newEnabled = ns.enabled,
				})
			end
		elseif os and not ns then
			table.insert(skillDiffs, { type = "removed", skillName = os.skillName, oldGroupIndex = os.groupIndex })
		elseif ns and not os then
			table.insert(skillDiffs, { type = "added", skillName = ns.skillName, newGroupIndex = ns.groupIndex, newEffLevel = ns.activeGem and ns.activeGem.effectiveLevel })
		end
	end

	-- Passive tree diffs
	local addedNodes, removedNodes, modeChangedNodes = {}, {}, {}
	for k, n in pairs(newSnap.tree) do
		local o = oldSnap.tree[k]
		if not o then
			table.insert(addedNodes, n)
		elseif o.allocMode ~= n.allocMode then
			table.insert(modeChangedNodes, { id = n.id, name = n.name, oldMode = o.allocMode, newMode = n.allocMode })
		end
	end
	for k, o in pairs(oldSnap.tree) do
		if not newSnap.tree[k] then
			table.insert(removedNodes, o)
		end
	end
	table.sort(addedNodes, function(a, b) return a.name < b.name end)
	table.sort(removedNodes, function(a, b) return a.name < b.name end)

	-- Causal attribution: test each atomic change on top of oldXml individually
	local attributions = {}
	if job.attribution ~= false then
		local units = {}
		for _, idiff in ipairs(itemDiffs) do
			local mut = {}
			if idiff.presentNew then
				mut.replaceItems = { { slotName = idiff.slotName, rawText = idiff.newRaw } }
			else
				mut.unequipSlots = { idiff.slotName }
			end
			table.insert(units, {
				category = "item",
				label = string.format("[%s] %s -> %s", idiff.slotName, idiff.oldName, idiff.newName),
				mutations = mut,
			})
		end

		if #jewelDiffs > 0 then
			local allRep, allRem = {}, {}
			for _, jd in ipairs(jewelDiffs) do
				if jd.presentNew then
					table.insert(allRep, { slotName = jd.slotName, rawText = jd.newRaw })
				else
					table.insert(allRem, jd.slotName)
				end
			end
			if #jewelDiffs <= 4 then
				for _, jd in ipairs(jewelDiffs) do
					local m = {}
					if jd.presentNew then m.replaceItems = { { slotName = jd.slotName, rawText = jd.newRaw } }
					else m.unequipSlots = { jd.slotName } end
					table.insert(units, {
						category = "jewel",
						label = string.format("[%s] %s -> %s", jd.slotName, jd.oldName, jd.newName),
						mutations = m,
					})
				end
			end
			if #jewelDiffs > 1 then
				table.insert(units, {
					category = "jewels_all",
					label = string.format("[All %d Changed Jewels]", #jewelDiffs),
					mutations = { replaceItems = allRep, unequipSlots = allRem },
				})
			end
		end

		for _, sd in ipairs(skillDiffs) do
			if sd.type == "modified" then
				local mutGems = {}
				local parts = {}
				if sd.oldEffLevel ~= sd.newEffLevel or sd.oldQuality ~= sd.newQuality then
					table.insert(mutGems, {
						groupIndex = sd.oldGroupIndex,
						level = sd.newLevel,
						corruptLevel = sd.newCorruptLevel,
						quality = sd.newQuality,
					})
					table.insert(parts, string.format("Lv%d/Q%d->Lv%d/Q%d", sd.oldEffLevel, sd.oldQuality, sd.newEffLevel, sd.newQuality))
				end
				-- Pair removed and added supports 1-for-1 where possible
				local minPair = math.min(#(sd.removedSupports or {}), #(sd.addedSupports or {}))
				for idx = 1, minPair do
					table.insert(mutGems, {
						groupIndex = sd.oldGroupIndex,
						swapSupport = { from = sd.removedSupports[idx], to = sd.addedSupports[idx] },
					})
					table.insert(parts, sd.removedSupports[idx] .. "->" .. sd.addedSupports[idx])
				end
				for idx = minPair + 1, #(sd.removedSupports or {}) do
					table.insert(mutGems, { groupIndex = sd.oldGroupIndex, removeSupport = sd.removedSupports[idx] })
					table.insert(parts, "-" .. sd.removedSupports[idx])
				end
				for idx = minPair + 1, #(sd.addedSupports or {}) do
					table.insert(mutGems, { groupIndex = sd.oldGroupIndex, addSupport = { name = sd.addedSupports[idx] } })
					table.insert(parts, "+" .. sd.addedSupports[idx])
				end
				if #mutGems > 0 then
					table.insert(units, {
						category = "skill",
						label = string.format("[Skill:%s] %s", sd.skillName, table.concat(parts, "; ")),
						mutations = { setGems = mutGems },
					})
				end
			end
		end

		if #addedNodes > 0 or #removedNodes > 0 or #modeChangedNodes > 0 then
			local remIds, addObjs, modeMap = {}, {}, {}
			for _, n in ipairs(removedNodes) do table.insert(remIds, n.id) end
			for _, n in ipairs(addedNodes) do table.insert(addObjs, { id = n.id, allocMode = n.allocMode }) end
			for _, m in ipairs(modeChangedNodes) do modeMap[tostring(m.id)] = m.newMode end
			table.insert(units, {
				category = "tree",
				label = string.format("[Passive Tree] +%d / -%d / ~%d mode", #addedNodes, #removedNodes, #modeChangedNodes),
				mutations = { setTree = { add = addObjs, remove = remIds, setAllocMode = modeMap } },
			})
		end

		for _, u in ipairs(units) do
			core.initBuild(oldXml, job.options)
			core.applyProfile(job.options)
			local mutLog = core.applyMutations(u.mutations)
			local st = core.evaluateBuildState({ baseState = oldState, fast = false, metricRef = oldState.primaryMetric })
			local summ = summarizeDelta(st, oldState)
			summ.label = u.label
			summ.category = u.category
			summ.applied = mutLog.applied
			summ.warnings = mutLog.warnings
			table.insert(attributions, summ)
		end
	end

	result.oldInitMeta = oldInit
	result.newInitMeta = newInit
	result.oldProfMeta = oldProf
	result.newProfMeta = newProf
	result.oldSummary = summarizeDelta(oldState, oldState)
	result.newSummary = summarizeDelta(newState, oldState)
	result.itemDiffs = itemDiffs
	result.jewelDiffs = jewelDiffs
	result.skillDiffs = skillDiffs
	result.treeDiffs = {
		added = addedNodes,
		removed = removedNodes,
		modeChanged = modeChangedNodes,
	}
	result.attributions = attributions

elseif cmd == "whatif" then
	local xml = core.readFile(job.xmlPath)
	local initMeta = core.initBuild(xml, job.options)
	local profMeta = core.applyProfile(job.options)
	local baseState = core.evaluateBuildState(job.options)

	local function runesOverLimit()
		local found = {}
		local env = build.calcsTab.mainEnv
		for _, names in ipairs(env and env.itemWarnings and env.itemWarnings.augmentLimitWarning or {}) do found[names] = true end
		return found
	end
	local overBefore = runesOverLimit()

	local scenarioResults = {}
	for _, sc in ipairs(job.scenarios or {}) do
		core.initBuild(xml, job.options)
		core.applyProfile(job.options)
		local mutLog = core.applyMutations(sc.mutations or {})
		for names in pairs(runesOverLimit()) do
			if not overBefore[names] then table.insert(mutLog.warnings, "More runes than the game allows: " .. names) end
		end
		local st = core.evaluateBuildState({ baseState = baseState, metricRef = baseState.primaryMetric })
		local summ = summarizeDelta(st, baseState)
		summ.name = sc.name or "Scenario"
		summ.applied = mutLog.applied
		summ.warnings = mutLog.warnings
		summ.errors = mutLog.errors
		if job.fullState then summ.state = { combos = st.combos, ws1 = st.ws1, ws2 = st.ws2, skills = st.skills, itemWarnings = st.itemWarnings } end
		table.insert(scenarioResults, summ)
	end

	result.initMeta = initMeta
	result.profMeta = profMeta
	result.baseline = summarizeDelta(baseState, baseState)
	result.scenarios = scenarioResults

elseif cmd == "supports" then
	local xml = core.readFile(job.xmlPath)
	local initMeta = core.initBuild(xml, job.options)
	local profMeta = core.applyProfile(job.options)
	local baseState = core.evaluateBuildState(job.options)

	-- Find target skill group
	local tIdx = nil
	local targetSkillName = job.skillName and tostring(job.skillName):lower() or nil
	if targetSkillName then
		for idx, group in ipairs(build.skillsTab.socketGroupList or {}) do
			if group.enabled ~= false and core.getGroupSkillName(group):lower() == targetSkillName then
				tIdx = idx
				break
			end
		end
	end
	if targetSkillName and not tIdx then
		local names = {}
		for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
			if group.enabled ~= false then table.insert(names, core.getGroupSkillName(group)) end
		end
		error("USER_ERROR: No enabled skill named '" .. tostring(job.skillName) .. "'. Skills: " .. table.concat(names, ", "), 0)
	end
	tIdx = tIdx or baseState.bestSkillGroupIndex or 1
	local tGroup = build.skillsTab.socketGroupList[tIdx]
	local tName = core.getGroupSkillName(tGroup)

	-- A damaging target outside the build's primary metric is optimized for its own damage;
	-- a utility target (aura, curse, ...) keeps being judged by the build's primary metric.
	local pm = baseState.primaryMetric or {}
	if pm.groupIndex and pm.groupIndex ~= tIdx then
		local own = core.evaluateBuildState({ fast = true, skipDefence = true, skillGroupIndices = { tIdx }, metric = job.options and job.options.metric })
		if own.primaryMetric.value > 0 and own.primaryMetric.groupIndex == tIdx then
			baseState.primaryMetric = own.primaryMetric
			baseState.bestSkillGroupIndex = tIdx
		end
	end

	-- Determine skill groups needed to accurately re-evaluate primaryMetric
	local evalGroupSet = { [tIdx] = true }
	if baseState.primaryMetric and baseState.primaryMetric.setupGroupIndex then
		evalGroupSet[baseState.primaryMetric.setupGroupIndex] = true
	end
	if baseState.primaryMetric and baseState.primaryMetric.detonatorGroupIndex then
		evalGroupSet[baseState.primaryMetric.detonatorGroupIndex] = true
	end
	local evalGroups = {}
	for k, _ in pairs(evalGroupSet) do table.insert(evalGroups, k) end

	local baseMetric = baseState.primaryMetric and baseState.primaryMetric.value or 0

	-- Collect current supports on tGroup
	local currentSupports = {}
	local supIndices = {}
	for idx, g in ipairs(tGroup.gemList or {}) do
		local gGe = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
		if gGe and gGe.support then
			table.insert(supIndices, idx)
		end
	end

	-- 1. Measure marginal contribution of each current enabled support
	for _, idx in ipairs(supIndices) do
		local g = tGroup.gemList[idx]
		local gName = (g.gemData and g.gemData.name) or g.nameSpec or "?"
		if g.enabled ~= false then
			g.enabled = false
			build.skillsTab:ProcessSocketGroup(tGroup)
			build.calcsTab:BuildOutput()
			local wSt = core.evaluateBuildState({ fast = true, skipDefence = true, skillGroupIndices = evalGroups, metricRef = baseState.primaryMetric })
			g.enabled = true
			build.skillsTab:ProcessSocketGroup(tGroup)
			local wVal = wSt.primaryMetric and wSt.primaryMetric.value or 0
			table.insert(currentSupports, {
				slotPos = idx,
				name = gName,
				morePrimaryMetricPct = core.roundNum(core.pctDelta(baseMetric, wVal), 2),
				withoutPrimaryMetricPct = core.roundNum(core.pctDelta(wVal, baseMetric), 2),
			})
		end
	end
	build.calcsTab:BuildOutput()

	-- Find activeSkill object matching primary grantedEffect in tGroup.displaySkillList
	local activeSkill = nil
	local pGe = core.getPrimaryGrantedEffect(tGroup, core.getGroupPrimaryActiveGem(tGroup))
	for _, ds in ipairs(tGroup.displaySkillList or {}) do
		if ds.activeEffect and ds.activeEffect.grantedEffect == pGe then
			activeSkill = ds
			break
		end
	end
	if not activeSkill and tGroup.displaySkillList then
		activeSkill = tGroup.displaySkillList[tGroup.mainActiveSkill or 1]
	end

	-- Gather all compatible support gems
	local compatSupports = {}
	if activeSkill then
		for gemId, gd in pairs(build.data.gems or {}) do
			local ge = gd.grantedEffect
			if ge and ge.support and not ge.hidden and not ge.fromItem and not ge.fromTree and not gd.uniqueTriggered then
				if calcLib.canGrantedEffectSupportActiveSkill(ge, activeSkill) then
					table.insert(compatSupports, { gemId = gemId, gemData = gd })
				end
			end
		end
	end

	-- 2. Algebra + Fast GetMiscCalculator sweep:
	--    Test adding each compatible support ONCE into #gemList + 1 (and same-family tier swaps into their matching slot),
	--    estimate (slot k -> cand c) via remove[k] * add[c], then exact-verify Top 25 via full evaluateBuildState!
	local fastOpts = { nodeAlloc = true, requirementsItems = true, requirementsGems = true, skipEHP = true }
	local scope = nil
	if baseState.primaryMetric and baseState.primaryMetric.setupGroupIndex == tIdx then scope = "setup"
	elseif baseState.primaryMetric and baseState.primaryMetric.detonatorGroupIndex == tIdx then scope = "detonator" end
	local fastEv = core.createFastMetricEvaluator(baseState, { scope = scope })
	local baseFastVal = fastEv.eval(nil, fastOpts)
	if (baseFastVal or 0) <= 0 then baseFastVal = baseMetric end

	local existingIds, existingFamilies = {}, {}
	local famToSlots = {}
	for _, idx in ipairs(supIndices) do
		local g = tGroup.gemList[idx]
		if g and g.gemData then
			existingIds[g.gemId] = true
			existingIds[g.gemData.name] = true
			for _, fam in ipairs((g.gemData.grantedEffect and g.gemData.grantedEffect.gemFamily) or {}) do
				existingFamilies[fam] = true
				famToSlots[fam] = famToSlots[fam] or {}
				table.insert(famToSlots[fam], idx)
			end
		end
	end

	local candPool = {}
	local extraSlotIdx = #(tGroup.gemList or {}) + 1
	local origExtra = tGroup.gemList[extraSlotIdx]

	-- Measure adding each non-family-conflicting compatible support ONCE, plus testing same-family tier swaps directly in their slot
	for _, cand in ipairs(compatSupports) do
		local cData = cand.gemData
		local cGe = cData.grantedEffect
		if not existingIds[cand.gemId] and not existingIds[cData.name] then
			local conflictSlots = {}
			local seenCS = {}
			for _, fam in ipairs(cGe.gemFamily or {}) do
				for _, sIdx in ipairs(famToSlots[fam] or {}) do
					if not seenCS[sIdx] then seenCS[sIdx] = true table.insert(conflictSlots, sIdx) end
				end
			end

			local newGem = {
				level = cData.naturalMaxLevel or 1, corruptLevel = 0, quality = 0, count = 1, enabled = true,
				enableGlobal1 = true, enableGlobal2 = true, gemId = cand.gemId, nameSpec = cData.name,
				skillId = cData.grantedEffectId, gemData = cData, statSet = {}, statSetCalcs = {},
			}

			if #conflictSlots == 0 then
				tGroup.gemList[extraSlotIdx] = newGem
				build.skillsTab:ProcessSocketGroup(tGroup)
				local okF, fVal = pcall(fastEv.eval, nil, fastOpts)
				tGroup.gemList[extraSlotIdx] = origExtra
				if okF and fVal and fVal > 0 then
					local mult = fVal / math.max(baseFastVal, 1e-6)
					-- Score against every existing support slot (and empty slot if <5)
					for _, cs in ipairs(currentSupports) do
						local removeFactor = 1 + (cs.withoutPrimaryMetricPct or 0) / 100
						local estPct = (mult * removeFactor - 1) * 100
						table.insert(candPool, {
							replaceSlot = cs.slotPos,
							fromSupport = cs.name,
							toSupport = cData.name,
							toGemId = cand.gemId,
							toLevel = cData.naturalMaxLevel or 1,
							estPct = estPct,
							isTierSwap = false,
						})
					end
					if #supIndices < 5 then
						table.insert(candPool, {
							replaceSlot = extraSlotIdx,
							fromSupport = "(Empty Link)",
							toSupport = cData.name,
							toGemId = cand.gemId,
							toLevel = cData.naturalMaxLevel or 1,
							estPct = (mult - 1) * 100,
							isTierSwap = false,
						})
					end
				end
			elseif #conflictSlots == 1 then
				-- Exact same-family tier swap check (e.g. Short Fuse II -> Short Fuse I) directly in that slot!
				local sIdx = conflictSlots[1]
				local origG = tGroup.gemList[sIdx]
				local origName = (origG.gemData and origG.gemData.name) or origG.nameSpec
				tGroup.gemList[sIdx] = newGem
				build.skillsTab:ProcessSocketGroup(tGroup)
				local okF, fVal = pcall(fastEv.eval, nil, fastOpts)
				tGroup.gemList[sIdx] = origG
				if okF and fVal and fVal > 0 then
					local estPct = ((fVal / math.max(baseFastVal, 1e-6)) - 1) * 100
					table.insert(candPool, {
						replaceSlot = sIdx,
						fromSupport = origName,
						toSupport = cData.name,
						toGemId = cand.gemId,
						toLevel = cData.naturalMaxLevel or 1,
						estPct = estPct,
						isTierSwap = true,
					})
				end
			end
		end
	end
	tGroup.gemList[extraSlotIdx] = origExtra
	build.skillsTab:ProcessSocketGroup(tGroup)
	fastEv.cleanup()

	table.sort(candPool, function(a, b)
		return (a.estPct or 0) > (b.estPct or 0)
	end)

	local pickedKeys = {}
	local refineList = {}
	local function addRefine(row)
		if #refineList >= 32 then return end
		local key = tostring(row.replaceSlot) .. ":" .. tostring(row.toGemId)
		if not pickedKeys[key] then
			pickedKeys[key] = true
			table.insert(refineList, row)
		end
	end
	local topLimit = math.min(tonumber(job.top) or 20, #candPool)
	-- 1. Top 15 distinct toSupport gems (best slot per support) so multi-slot duplicates don't crowd out other gems
	local seenToSupport = {}
	local distinctCount = 0
	for _, c in ipairs(candPool) do
		if not seenToSupport[c.toSupport] then
			seenToSupport[c.toSupport] = true
			addRefine(c)
			distinctCount = distinctCount + 1
			if distinctCount >= 15 then break end
		end
	end
	-- 2. All positive same-family tier swaps (e.g. Short Fuse II -> Short Fuse I)
	for _, c in ipairs(candPool) do
		if c.isTierSwap and (c.estPct or 0) > 0.5 then addRefine(c) end
	end
	-- 3. Top 10 raw combinations & best swap per existing support slot
	for i = 1, math.min(10, #candPool) do addRefine(candPool[i]) end
	local perSlotBest = {}
	for _, c in ipairs(candPool) do
		if not perSlotBest[c.fromSupport] then
			perSlotBest[c.fromSupport] = c
			addRefine(c)
		end
	end

	local testPositions = {}
	for _, cs in ipairs(currentSupports) do table.insert(testPositions, cs.slotPos) end
	if #supIndices < 5 then table.insert(testPositions, extraSlotIdx) end

	-- Exact refinement of Top 15 swaps (pass fast = false + skillGroupIndices = evalGroups so EHP is accurate, NOT -100%!)
	local refinedSwaps = {}
	for _, cand in ipairs(refineList) do
		local idx = cand.replaceSlot
		local origGem = tGroup.gemList[idx]
		local toId, toData = core.findGemDataByName(cand.toSupport, true)
		if toData then
			tGroup.gemList[idx] = {
				level = cand.toLevel or toData.naturalMaxLevel or 1,
				corruptLevel = 0, quality = 0, count = 1, enabled = true,
				enableGlobal1 = true, enableGlobal2 = true,
				gemId = toId, nameSpec = toData.name,
				skillId = toData.grantedEffectId, gemData = toData,
				statSet = {}, statSetCalcs = {},
			}
			build.skillsTab:ProcessSocketGroup(tGroup)
			build.calcsTab:BuildOutput()
			local exactSt = core.evaluateBuildState({ baseState = baseState, fast = false, skillGroupIndices = evalGroups, metricRef = baseState.primaryMetric })
			local summ = summarizeDelta(exactSt, baseState)
			summ.fromSupport = cand.fromSupport
			summ.toSupport = cand.toSupport
			summ.toDescription = toData.grantedEffect and toData.grantedEffect.description
			summ.replaceSlot = idx
			local updatedRow = findSkillRow(exactSt, tIdx)
			if updatedRow and updatedRow.statSets[1] then
				local ss = updatedRow.statSets[1]
				summ.skillStats = {
					aoe = ss.AreaOfEffectRadiusMetres,
					cooldown = ss.Cooldown,
					speed = ss.Speed,
					proj = ss.ProjectileCount,
					manaCost = ss.ManaCost,
				}
			end
			table.insert(refinedSwaps, summ)
		end
		tGroup.gemList[idx] = origGem
		build.skillsTab:ProcessSocketGroup(tGroup)
	end
	build.calcsTab:BuildOutput()

	table.sort(refinedSwaps, function(a, b)
		if (a.dPrimaryMetric or 0) ~= (b.dPrimaryMetric or 0) then
			return (a.dPrimaryMetric or 0) > (b.dPrimaryMetric or 0)
		end
		return (a.dWs2EHP or 0) > (b.dWs2EHP or 0)
	end)

	local topSwaps = {}
	for i = 1, math.min(topLimit, #refinedSwaps) do
		table.insert(topSwaps, refinedSwaps[i])
	end

	result.initMeta = initMeta
	result.profMeta = profMeta
	result.skillName = tName
	result.groupIndex = tIdx
	result.baseline = summarizeDelta(baseState, baseState)
	result.currentSupports = currentSupports
	result.bestSwaps = topSwaps

elseif cmd == "tree" then
	local xml = core.readFile(job.xmlPath)
	local initMeta = core.initBuild(xml, job.options)
	local profMeta = core.applyProfile(job.options)
	local baseState = core.evaluateBuildState(job.options)
	local baseMetric = baseState.primaryMetric and baseState.primaryMetric.value or 0

	build.spec:BuildAllDependsAndPaths()
	local maxDist = tonumber(job.maxDist) or 5
	local modeFilter = tostring(job.mode or "all"):lower()
	local modesToTest = {}
	if modeFilter == "main" or modeFilter == "0" then modesToTest = { 0 }
	elseif modeFilter == "ws1" or modeFilter == "1" then modesToTest = { 1 }
	elseif modeFilter == "ws2" or modeFilter == "2" then modesToTest = { 2 }
	else modesToTest = { 0, 1, 2 } end

	local occupiedSockets = {}
	for nodeId, slot in pairs(build.itemsTab.sockets or {}) do
		if slot.selItemId and slot.selItemId > 0 then occupiedSockets[nodeId] = true end
	end

	local function isExcludedNode(n)
		if not n or not n.group or n.ascendancyName then return true end
		if n.type == "ClassStart" or n.type == "AscendClassStart" or n.type == "Mastery" then return true end
		if n.isMastery or n.isOnlyImage or n.isMultipleChoiceOption then return true end
		local dn = n.dn or ""
		if dn:match("Venom Draught") or dn:match("Gemrot") then return true end
		return false
	end

	local evalGroupSet = {}
	if baseState.primaryMetric and baseState.primaryMetric.setupGroupIndex then
		evalGroupSet[baseState.primaryMetric.setupGroupIndex] = true
	end
	if baseState.primaryMetric and baseState.primaryMetric.detonatorGroupIndex then
		evalGroupSet[baseState.primaryMetric.detonatorGroupIndex] = true
	end
	if baseState.bestSkillGroupIndex then
		evalGroupSet[baseState.bestSkillGroupIndex] = true
	end
	local evalGroups = {}
	for k, _ in pairs(evalGroupSet) do table.insert(evalGroups, k) end

	-- Single multi-source BFS per allocMode (replaces ~4,500 GetAllocationPath calls with 3 instant BFS sweeps!)
	local function computePathsForMode(allocMode)
		local paths = {}
		local dists = {}
		local q = {}
		local qStart, qLen = 1, 0
		for _, n in pairs(build.spec.allocNodes or {}) do
			local nm = n.allocMode or 0
			if nm == 0 or (allocMode > 0 and nm == allocMode) then
				dists[n.id] = 0
				paths[n.id] = {}
				qLen = qLen + 1
				q[qLen] = n
			end
		end
		-- Radius jewel nodes (From Nothing / Intuitive Leap): 1 point direct allocation
		for id, n in pairs(build.spec.nodes or {}) do
			if not n.alloc and not isExcludedNode(n) and #(n.intuitiveLeapLikesAffecting or {}) > 0 then
				local forcedGlobal = (n.type == "Keystone" or n.type == "Socket" or n.containJewelSocket)
				if not forcedGlobal or allocMode == 0 then
					dists[id] = 1
					paths[id] = { n }
				end
			end
		end
		while qStart <= qLen do
			local cur = q[qStart]
			qStart = qStart + 1
			local cDist = dists[cur.id]
			if cDist < maxDist then
				local curPath = paths[cur.id]
				local constraintOk = true
				if cur.unlockConstraint then
					for _, reqId in ipairs(cur.unlockConstraint.nodes or {}) do
						if not (build.spec.nodes[reqId] and build.spec.nodes[reqId].alloc) then constraintOk = false break end
					end
				end
				if constraintOk then
					for _, other in ipairs(cur.linked or {}) do
						if not other.alloc and not isExcludedNode(other) and not (other.isOnlyWeaponSet and allocMode == 0) then
							local isGlobalBlock = allocMode > 0 and (other.type == "Keystone" or other.type == "Socket" or other.containJewelSocket)
							if not isGlobalBlock then
								local nDist = cDist + 1
								if nDist <= maxDist and (not dists[other.id] or nDist < dists[other.id]) then
									local okOther = true
									if other.unlockConstraint then
										for _, reqId in ipairs(other.unlockConstraint.nodes or {}) do
											if not (build.spec.nodes[reqId] and build.spec.nodes[reqId].alloc) then okOther = false break end
										end
									end
									if okOther then
										dists[other.id] = nDist
										local np = {}
										for i = 1, #curPath do np[i] = curPath[i] end
										np[#np + 1] = other
										paths[other.id] = np
										qLen = qLen + 1
										q[qLen] = other
									end
								end
							end
						end
					end
				end
			end
		end
		return paths
	end

	-- Compute Main(0), WS1(1), WS2(2) paths once in ~0.01s
	local pathsByMode = {}
	for _, m in ipairs({ 0, 1, 2 }) do
		pathsByMode[m] = computePathsForMode(m)
	end
	local wantMode = {}
	for _, m in ipairs(modesToTest) do wantMode[m] = true end

	-- 1. Unallocated node sweep using single Main-path pass + WS-only unique branches (~0.05s/node)
	local fastTreeDpsOpts = { nodeAlloc = false, requirementsItems = true, requirementsGems = true, skipEHP = true }
	local fastTreeEhpOpts = { nodeAlloc = false, requirementsItems = true, requirementsGems = true, skipEHP = false }
	local fastTreeEv = core.createFastMetricEvaluator(baseState, { metric = job.options and job.options.metric })
	local baseTreeVal, baseTreeEHP = fastTreeEv.eval({}, fastTreeEhpOpts)
	if (baseTreeVal or 0) <= 0 then baseTreeVal = baseMetric end
	if (baseTreeEHP or 0) <= 0 then baseTreeEHP = math.min(baseState.ws1.TotalEHP or 1, baseState.ws2.TotalEHP or 1) end

	local function isDefStatsText(s)
		local l = (s or ""):lower()
		return l:find("life") or l:find("energy shield") or l:find("armour") or l:find("evasion")
			or l:find("resist") or l:find("block") or l:find("recoup") or l:find("regen")
			or l:find("defences") or l:find("stun")
	end

	local unallocCands = {}
	local seenPathSig = {}
	local evalModesOrder = { 0, 1, 2 }
	for _, allocMode in ipairs(evalModesOrder) do
		if wantMode[allocMode] then
			for id, pathNodes in pairs(pathsByMode[allocMode] or {}) do
				local node = build.spec.nodes[id]
				if node and #pathNodes >= 1 and #pathNodes <= maxDist and (node.type == "Notable" or node.type == "Keystone" or node.type == "Socket" or #pathNodes == 1) then
					local ids = {}
					for _, pn in ipairs(pathNodes) do table.insert(ids, pn.id) end
					local pathKey = tostring(id) .. ":" .. table.concat(ids, ",")
					-- If mode 1 or 2 uses the EXACT same path as mode 0 (and mode 0 was already tested), skip redundant GetMiscCalculator call!
					local alreadyAsMain = (allocMode > 0) and wantMode[0] and (seenPathSig[pathKey] == true)
					if not alreadyAsMain then
						seenPathSig[pathKey] = true
						local addSet, savedModes = {}, {}
						for _, pn in ipairs(pathNodes) do
							savedModes[pn] = pn.allocMode
							pn.allocMode = (pn.type == "Keystone" or pn.type == "Socket" or pn.containJewelSocket) and 0 or allocMode
							addSet[pn] = true
						end
						local statsText = table.concat(node.sd or {}, "; ")
						local callOpts = (allocMode == 0 and isDefStatsText(statsText)) and fastTreeEhpOpts or fastTreeDpsOpts
						local okS, fVal, fEHP = pcall(fastTreeEv.eval, { addNodes = addSet }, callOpts)
						for pn, om in pairs(savedModes) do pn.allocMode = om end
						if okS and fVal then
							local pts = #ids
							local dDPS = core.pctDelta(fVal, baseTreeVal)
							local dEHP = callOpts.skipEHP and 0 or core.pctDelta(fEHP, baseTreeEHP)
							table.insert(unallocCands, {
								nodeId = id,
								name = node.dn or tostring(id),
								type = node.type,
								allocMode = allocMode,
								radiusLeap = #(node.intuitiveLeapLikesAffecting or {}) > 0,
								stats = statsText,
								points = pts,
								pathIds = ids,
								dPrimaryMetric = core.roundNum(dDPS, 2),
								dpsPerPoint = core.roundNum(dDPS / pts, 2),
								dMinEHP = core.roundNum(dEHP, 2),
								ehpPerPoint = core.roundNum(dEHP / pts, 2),
								dWs1EHP = core.roundNum(dEHP, 2),
								dWs2EHP = core.roundNum(dEHP, 2),
							})
						end
					end
				end
			end
		end
	end
	fastTreeEv.cleanup()

	-- Exact refinement of Top 12 Offense + Top 8 EHP + up to 6 Notable "faster" nodes (catches IgniteFaster & BABY_IGNITE_HAZARD!)
	table.sort(unallocCands, function(a, b) return (a.dpsPerPoint or 0) > (b.dpsPerPoint or 0) end)
	local refineKeys = {}
	local toRefine = {}
	local function addTreeRefine(c)
		local k = tostring(c.allocMode) .. ":" .. tostring(c.nodeId)
		if not refineKeys[k] then refineKeys[k] = true table.insert(toRefine, c) end
	end
	for i = 1, math.min(math.max(12, tonumber(job.top) or 15), #unallocCands) do addTreeRefine(unallocCands[i]) end
	local ehpSortTemp = {}
	for _, c in ipairs(unallocCands) do table.insert(ehpSortTemp, c) end
	table.sort(ehpSortTemp, function(a, b) return (a.ehpPerPoint or 0) > (b.ehpPerPoint or 0) end)
	for i = 1, math.min(8, #ehpSortTemp) do addTreeRefine(ehpSortTemp[i]) end
	local fasterAdded = 0
	for _, c in ipairs(unallocCands) do
		if fasterAdded >= 6 then break end
		local sl = (c.stats or ""):lower()
		if (c.type == "Notable" or c.points == 1) and sl:find("faster") then
			addTreeRefine(c)
			fasterAdded = fasterAdded + 1
		end
	end
	for _, c in ipairs(toRefine) do
		local saved = {}
		for _, pid in ipairs(c.pathIds) do
			local pn = build.spec.nodes[pid]
			saved[pn] = { alloc = pn.alloc, allocMode = pn.allocMode }
			pn.alloc = true
			pn.allocMode = (pn.type == "Keystone" or pn.type == "Socket" or pn.containJewelSocket) and 0 or c.allocMode
			build.spec.allocNodes[pid] = pn
		end
		local okE, st = pcall(core.evaluateBuildState, { baseState = baseState, fast = false, skillGroupIndices = evalGroups, metricRef = baseState.primaryMetric })
		for pn, sv in pairs(saved) do
			pn.alloc = sv.alloc
			pn.allocMode = sv.allocMode
			build.spec.allocNodes[pn.id] = sv.alloc and pn or nil
		end
		if okE and st and st.primaryMetric then
			local pts = c.points
			local dDPS = core.pctDelta(st.primaryMetric.value, baseMetric)
			local dW1 = core.pctDelta(st.ws1 and st.ws1.TotalEHP, baseState.ws1.TotalEHP)
			local dW2 = core.pctDelta(st.ws2 and st.ws2.TotalEHP, baseState.ws2.TotalEHP)
			local dEHP = math.min(dW1, dW2)
			c.dPrimaryMetric = core.roundNum(dDPS, 2)
			c.dpsPerPoint = core.roundNum(dDPS / pts, 2)
			c.dMinEHP = core.roundNum(dEHP, 2)
			c.ehpPerPoint = core.roundNum(dEHP / pts, 2)
			c.dWs1EHP = core.roundNum(dW1, 2)
			c.dWs2EHP = core.roundNum(dW2, 2)
			c.hazards = st.hazards
			c.dropInSafe = st.dropInSafe
		end
	end

	local isTreeValidWithout = core.createTreeValidator()

	-- 2. Refund candidates (valid connected leaves/sub-branches) using fast evaluator then checking dual-set reqs
	local fastRefOpts = { nodeAlloc = false, requirementsItems = true, requirementsGems = true, skipEHP = true }
	local fastRefEv = core.createFastMetricEvaluator(baseState, { metric = job.options and job.options.metric })
	local baseRefVal = fastRefEv.eval({}, fastRefOpts)
	if (baseRefVal or 0) <= 0 then baseRefVal = baseMetric end

	local refunds = {}
	local seenRemSigs = {}
	for id, node in pairs(build.spec.allocNodes or {}) do
		if node.alloc and not isExcludedNode(node) and not core.isFreeNode(node) and not occupiedSockets[id] and node.depends and #node.depends >= 1 and #node.depends <= 4 then
			local skip = false
			local ids = {}
			local remSet = {}
			for _, dep in ipairs(node.depends) do
				if dep ~= node and (isExcludedNode(dep) or occupiedSockets[dep.id]) then
					skip = true
					break
				end
				if dep.type == "ClassStart" or dep.ascendancyName or occupiedSockets[dep.id] then
					skip = true
					break
				end
				table.insert(ids, dep.id)
				remSet[dep] = true
			end
			if not skip then
				table.sort(ids)
				local sig = table.concat(ids, ",")
				if not seenRemSigs[sig] then
					seenRemSigs[sig] = true
					if isTreeValidWithout(remSet) then
						local okS, fVal, _, rOut = pcall(fastRefEv.eval, { removeNodes = remSet }, fastRefOpts)
						if okS and fVal then
							local pts = #ids
							local dDPS = core.pctDelta(fVal, baseRefVal)
							local dualReqOk = (rOut.Str or 0) >= (rOut.ReqStr or 0) and (rOut.Dex or 0) >= (rOut.ReqDex or 0) and (rOut.Int or 0) >= (rOut.ReqInt or 0)
							table.insert(refunds, {
								nodeId = id,
								name = node.dn or tostring(id),
								allocMode = node.allocMode or 0,
								stats = table.concat(node.sd or {}, "; "),
								points = pts,
								dependentIds = ids,
								dPrimaryMetric = core.roundNum(dDPS, 2),
								dpsPerPoint = core.roundNum(dDPS / pts, 2),
								dMinEHP = 0,
								dualReqOk = dualReqOk,
								breaks = {},
							})
						end
					end
				end
			end
		end
	end
	fastRefEv.cleanup()
	table.sort(refunds, function(a, b)
		if a.dualReqOk ~= b.dualReqOk then return a.dualReqOk end
		return (a.dpsPerPoint or 0) > (b.dpsPerPoint or 0)
	end)
	-- Only exactly verified rows are reported: an unverified estimate must never outrank a verified one
	local topN = tonumber(job.top) or 15
	for i = #refunds, math.max(topN, 10) + 1, -1 do refunds[i] = nil end
	for i = 1, #refunds do
		local c = refunds[i]
		local saved = {}
		for _, rid in ipairs(c.dependentIds) do
			local pn = build.spec.nodes[rid]
			saved[pn] = { alloc = pn.alloc, allocMode = pn.allocMode }
			pn.alloc = false
			pn.allocMode = 0
			build.spec.allocNodes[rid] = nil
		end
		local okE, st = pcall(core.evaluateBuildState, { baseState = baseState, fast = false, skillGroupIndices = evalGroups, metricRef = baseState.primaryMetric })
		for pn, sv in pairs(saved) do
			pn.alloc = sv.alloc
			pn.allocMode = sv.allocMode
			build.spec.allocNodes[pn.id] = pn
		end
		if okE and st and st.primaryMetric then
			local pts = c.points
			local dDPS = core.pctDelta(st.primaryMetric.value, baseMetric)
			local dW1 = core.pctDelta(st.ws1 and st.ws1.TotalEHP, baseState.ws1.TotalEHP)
			local dW2 = core.pctDelta(st.ws2 and st.ws2.TotalEHP, baseState.ws2.TotalEHP)
			c.dPrimaryMetric = core.roundNum(dDPS, 2)
			c.dpsPerPoint = core.roundNum(dDPS / pts, 2)
			c.dMinEHP = core.roundNum(math.min(dW1, dW2), 2)
			c.dualReqOk = (#(st.breaks or {}) == 0)
			c.breaks = st.breaks
		end
	end

	-- 3. WS -> Main travel node promotion candidates (frees a WS point without changing passive effect, check if Main point can move from WS to Main)
	local promotions = {}
	for id, node in pairs(build.spec.allocNodes or {}) do
		local m = node.allocMode or 0
		if m > 0 and not isExcludedNode(node) and not node.isOnlyWeaponSet then
			local adjMain = false
			for _, nb in ipairs(node.linked or {}) do
				if nb.alloc and (nb.allocMode or 0) == 0 then adjMain = true break end
			end
			if adjMain then
				table.insert(promotions, {
					nodeId = id,
					name = node.dn or tostring(id),
					currentMode = m,
					stats = table.concat(node.sd or {}, "; "),
				})
			end
		end
	end

	table.sort(unallocCands, function(a, b)
		if (a.dpsPerPoint or 0) ~= (b.dpsPerPoint or 0) then
			return (a.dpsPerPoint or 0) > (b.dpsPerPoint or 0)
		end
		return (a.ehpPerPoint or 0) > (b.ehpPerPoint or 0)
	end)
	local ehpCands = {}
	for _, v in ipairs(unallocCands) do table.insert(ehpCands, v) end
	table.sort(ehpCands, function(a, b)
		if (a.ehpPerPoint or 0) ~= (b.ehpPerPoint or 0) then
			return (a.ehpPerPoint or 0) > (b.ehpPerPoint or 0)
		end
		return (a.dpsPerPoint or 0) > (b.dpsPerPoint or 0)
	end)

	table.sort(refunds, function(a, b)
		if a.dualReqOk ~= b.dualReqOk then return a.dualReqOk end
		if (a.dpsPerPoint or 0) ~= (b.dpsPerPoint or 0) then
			return (a.dpsPerPoint or 0) > (b.dpsPerPoint or 0)
		end
		return (a.dMinEHP or 0) > (b.dMinEHP or 0)
	end)

	local bestOff, bestEhp, weakAlloc = {}, {}, {}
	for i = 1, math.min(topN, #unallocCands) do
		local c = copyTable(unallocCands[i], true)
		c.addObjs = nil
		table.insert(bestOff, c)
	end
	for i = 1, math.min(topN, #ehpCands) do
		local c = copyTable(ehpCands[i], true)
		c.addObjs = nil
		table.insert(bestEhp, c)
	end
	for i = 1, math.min(topN, #refunds) do
		table.insert(weakAlloc, refunds[i])
	end

	result.initMeta = initMeta
	result.profMeta = profMeta
	result.baseline = summarizeDelta(baseState, baseState)
	result.bestOffense = bestOff
	result.bestEHP = bestEhp
	result.weakestAllocated = weakAlloc
	result.wsToMainPromotions = promotions
end

core.writeFile(outJsonPath, dkjson.encode(result, { indent = true }))
print("OK:" .. cmd .. " -> " .. outJsonPath)
