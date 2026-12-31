-- Universal PoE2 1.0.1 Headless Engine Core (pob_core.lua)
-- Shared by pob_sim.lua, pob_scanner.lua, and pob_eval_items.lua.
-- Requires cwd = vendor/PathOfBuilding-PoE2/src and LUA_PATH set appropriately.

local dkjson = require("dkjson")
local bor = require("bit").bor

local M = {}
M.VERSION = "2.0.0-poe2-1.0.1"

local CATALYST_NAMES = {
	"Flesh",
	"Neural",
	"Carapace",
	"Uul-Netol's",
	"Xoph's",
	"Tul's",
	"Esh's",
	"Chayula's",
	"Reaver",
	"Sibilant",
	"Skittering",
	"Adaptive",
	"Necrotic",
}

local REGULAR_SLOTS = {
	"Weapon 1", "Weapon 2",
	"Weapon 1 Swap", "Weapon 2 Swap",
	"Helmet", "Body Armour", "Gloves", "Boots",
	"Amulet", "Ring 1", "Ring 2", "Ring 3", "Belt",
	"Flask 1", "Flask 2",
	"Charm 1", "Charm 2", "Charm 3", "Charm 4", "Charm 5", "Charm 6",
}

function M.readFile(path)
	local f, err = io.open(path, "rb")
	if not f then error("Cannot open file " .. tostring(path) .. ": " .. tostring(err)) end
	local content = f:read("*a")
	f:close()
	return content
end

function M.writeFile(path, content)
	local f, err = io.open(path, "wb")
	if not f then error("Cannot write file " .. tostring(path) .. ": " .. tostring(err)) end
	f:write(content)
	f:close()
end

function M.stripColors(str)
	if not str then return "" end
	return tostring(str):gsub("%^%d", ""):gsub("%^x%x%x%x%x%x%x", "")
end

function M.roundNum(val, decimals)
	if val == nil then return nil end
	local num = tonumber(val)
	if not num or num ~= num then return nil end
	if num == math.huge or num == -math.huge then return nil end
	local mult = 10 ^ (decimals or 2)
	return math.floor(num * mult + 0.5) / mult
end

function M.pctDelta(newVal, baseVal)
	local n = tonumber(newVal) or 0
	local b = tonumber(baseVal) or 0
	if b == 0 then
		if n == 0 then return 0 end
		return n > 0 and 100 or -100
	end
	return ((n - b) / b) * 100
end

local function trim(s)
	return tostring(s or ""):gsub("^%s+", ""):gsub("%s+$", "")
end

local function findInArray(arr, value)
	for i, v in ipairs(arr or {}) do
		if v == value then return i end
	end
	return nil
end

local function getCalcs()
	return build.calcsTab.calcs
end

-- Patch missing PoE2 1.0.1 skillStatMap entries cleanly in memory without modifying vendor git files
function M.patchPoE2RuntimeData()
	local d = (build and build.data) or data
	if not d or not d.skillStatMap then return false end
	if d._pobCorePatched101 then return true end
	local template = d.skillStatMap["active_skill_damage_+%_final"]
	if template and not d.skillStatMap["active_skill_faster_burn_%_final"] then
		local patched = copyTable(template, true)
		if patched and patched[1] then
			patched[1].name = "IgniteFaster"
			patched[1].type = "MORE"
			patched[1].flags = 0
			patched[1].keywordFlags = 0
			patched[1].source = nil
			d.skillStatMap["active_skill_faster_burn_%_final"] = patched
		end
	end
	-- "Consumes 5 Heat if possible to ...": counts only while the condition set by patchHeat holds
	for stat, like in pairs({
		["ignite_effect_+%_final_if_heat_is_consumed"] = "active_skill_ignite_effect_+%_final",
		["active_skill_all_damage_%_as_fire_if_heat_is_consumed"] = "active_skill_base_all_damage_%_to_gain_as_fire",
	}) do
		if d.skillStatMap[like] and not d.skillStatMap[stat] then
			local patched = copyTable(d.skillStatMap[like])
			table.insert(patched[1], { type = "Condition", var = "HeatConsumed" })
			d.skillStatMap[stat] = patched
		end
	end
	d._pobCorePatched101 = true
	return true
end

local function patchBuildCalcsWeaponSetBuffs()
	local c = build and build.calcsTab and build.calcsTab.calcs
	if not c or c._pobCoreWrappedBuffs then return end
	local origGetSkillBuffs = c.getSkillBuffs
	if type(origGetSkillBuffs) == "function" then
		c.getSkillBuffs = function(env, activeSkill, skillModList)
			if activeSkill and activeSkill.socketGroup and env and env.weaponSet then
				if activeSkill.socketGroup["set" .. env.weaponSet] == false then
					local st = activeSkill.skillTypes
					if st and (st[SkillType.Persistent] or st[SkillType.HasReservation] or st[SkillType.OngoingSkill]) then
						return {}
					end
				end
			end
			return origGetSkillBuffs(env, activeSkill, skillModList)
		end
		c._pobCoreWrappedBuffs = true
	end
end

local function normStat(text)
	return (tostring(text or ""):lower():gsub("%s+", " "):gsub("^ ", ""):gsub(" $", ""))
end

-- Exports made before quest rewards became passives keep the reward choices in <Config> and say nothing about the
-- fixed rewards (spirit skulls, resistances, life). This PoB ignores both, so allocate the matching passives.
function M.restoreLegacyQuests()
	local chosen, found = {}, false
	for key, value in pairs((build.configTab and build.configTab.input) or {}) do
		if tostring(key):match("^questAct") then
			found = true
			if type(value) == "string" then
				for line in (value .. "\n"):gmatch("([^\n]*)\n") do
					if #normStat(line) > 0 then chosen[normStat(line)] = true end
				end
			end
		end
	end
	if not found then return nil end
	for _, node in pairs(build.spec.allocNodes) do
		if node.isQuestReward then return nil end
	end
	local function allChosen(stats)
		if #(stats or {}) == 0 then return false end
		for _, st in ipairs(stats) do
			if not chosen[normStat(st)] then return false end
		end
		return true
	end
	-- Rewards every character gets. The optional "Boon" rewards are left out: old exports never mention them.
	local fixed = {
		["Gembloom Skull"] = true, ["Gemrot Skull"] = true, ["Gemcrust Skull"] = true, ["The Flame Core"] = true,
		["Sisters of Garukhan"] = true, ["Head of the Winter Wolf"] = true, ["Candlemass' Essence"] = true,
		["Mysterious Vial"] = true, ["Eye of Hinekora"] = true,
	}
	local restored = {}
	local function alloc(id)
		local node = build.spec.nodes[id]
		node.alloc = true
		node.allocMode = 0
		build.spec.allocNodes[id] = node
		table.insert(restored, node.dn)
	end
	for id, node in pairs(build.spec.nodes) do
		if node.isQuestReward then
			if #(node.options or {}) > 0 then
				for _, opt in ipairs(node.options) do
					if allChosen(opt.sd or opt.stats) and build.spec:SwitchVariantNode(id, opt.effectId) then
						alloc(id)
						break
					end
				end
			elseif fixed[node.dn] or allChosen(node.sd) then
				alloc(id)
			end
		end
	end
	table.sort(restored)
	return restored
end

-- Compare the stats stored in the export with what this engine computes for the untouched build.
function M.checkExport(xmlText)
	local out = build.calcsTab.mainOutput or {}
	local res = { compared = 0, different = 0, mismatches = {} }
	for tag in xmlText:gmatch("<PlayerStat[^>]*>") do
		local stat, val = tag:match('stat="([^"]+)"'), tonumber(tag:match('value="([^"]+)"'))
		local mine = stat and tonumber(out[stat])
		-- "Spec:" entries only say which part of the tree a bonus came from; old exports file quest rewards elsewhere
		if val and mine and not stat:match("^Spec:") and val == val and math.abs(val) ~= math.huge then
			res.compared = res.compared + 1
			if math.abs(val - mine) > math.max(0.05, math.abs(val) * 0.005) then
				res.different = res.different + 1
				table.insert(res.mismatches, { stat = stat, export = M.roundNum(val, 2), engine = M.roundNum(mine, 2) })
			end
		end
	end
	table.sort(res.mismatches, function(a, b) return a.stat < b.stat end)
	-- What the owner saw in PoB for the selected skill, with the enemy and conditions set there
	local saved = tonumber(xmlText:match('<PlayerStat stat="CombinedDPS" value="([^"]+)"'))
	local mainGroup = build.skillsTab.socketGroupList[build.mainSocketGroup]
	if saved and saved > 0 and mainGroup then
		res.savedDPS, res.savedSkill = M.roundNum(saved, 1), M.getGroupSkillName(mainGroup)
	end
	return res
end

function M.initBuild(xmlText, options)
	options = options or {}
	heatModelled = false
	M.patchPoE2RuntimeData()
	loadBuildFromXML(xmlText, options.buildName or "PoB2Engine")
	runCallback("OnFrame")
	patchBuildCalcsWeaponSetBuffs()

	local xmlActiveSpec = tonumber(xmlText:match('<Tree[^>]-activeSpec="(%d+)"')) or 1
	local targetSpec = tonumber(options.specIndex) or xmlActiveSpec
	if build.treeTab and build.treeTab.specList and build.treeTab.specList[targetSpec] then
		if build.treeTab.activeSpec ~= targetSpec then
			build.treeTab:SetActiveSpec(targetSpec)
		end
	end

	if options.skillSetId and build.skillsTab and build.skillsTab.skillSets and build.skillsTab.skillSets[options.skillSetId] then
		build.skillsTab:SetActiveSkillSet(options.skillSetId)
	end
	if options.itemSetId and build.itemsTab and build.itemsTab.itemSets and build.itemsTab.itemSets[options.itemSetId] then
		build.itemsTab:SetActiveItemSet(options.itemSetId)
	end
	if options.configSetId and build.configTab and build.configTab.configSets and build.configTab.configSets[options.configSetId] then
		build.configTab:SetActiveConfigSet(options.configSetId)
	end

	local restoredQuests = M.restoreLegacyQuests()

	build.itemsTab:PopulateSlots()
	build.itemsTab:UpdateSockets()
	build.spec:BuildAllDependsAndPaths()
	build.configTab:BuildModList()
	build.calcsTab:BuildOutput()

	local overridden = targetSpec ~= xmlActiveSpec or options.skillSetId or options.itemSetId or options.configSetId
	return {
		restoredQuests = restoredQuests,
		exportCheck = not overridden and M.checkExport(xmlText) or nil,
		activeSpec = build.treeTab and build.treeTab.activeSpec or 1,
		xmlActiveSpec = xmlActiveSpec,
		specCount = build.treeTab and build.treeTab.specList and #build.treeTab.specList or 1,
	}
end

function M.getGroupPrimaryActiveGem(group)
	if not group or not group.gemList then return nil end
	local switchedOff = nil
	for _, g in ipairs(group.gemList) do
		local ge = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
		local isActive = ge and not ge.support
		if not isActive and g.gemData and g.gemData.grantedEffectList then
			for _, gel in ipairs(g.gemData.grantedEffectList) do
				if not gel.support and not gel.hideFromSideBar then isActive = true end
			end
		end
		if isActive then
			if g.enabled ~= false then return g end
			switchedOff = switchedOff or g
		end
	end
	return switchedOff or group.gemList[1]
end

-- Whether the group gives a skill: PoB ignores a group, or a gem in it, that its owner switched off
local function isGroupInUse(group)
	if group.enabled == false or not group.gemList or #group.gemList == 0 then return false end
	return M.getGroupPrimaryActiveGem(group).enabled ~= false
end

function M.getPrimaryGrantedEffect(group, activeGem)
	if group and group.displaySkillList then
		local ds = group.displaySkillList[group.mainActiveSkill or 1]
		local dge = ds and ds.activeEffect and ds.activeEffect.grantedEffect
		if dge and not dge.support and not dge.hideFromSideBar and dge.statSets and dge.statSets[1] then
			return dge
		end
	end
	if activeGem and activeGem.gemData and activeGem.gemData.grantedEffectList then
		local gName = activeGem.gemData.name
		local firstValid = nil
		for _, gel in ipairs(activeGem.gemData.grantedEffectList) do
			if not gel.support and not gel.hideFromSideBar and gel.statSets and gel.statSets[1] then
				if gel.name == gName then return gel end
				if not firstValid then firstValid = gel end
			end
		end
		if firstValid then return firstValid end
	end
	if activeGem then
		return activeGem.grantedEffect or (activeGem.gemData and activeGem.gemData.grantedEffect)
	end
	return nil
end

function M.getGroupSkillName(group)
	local g = M.getGroupPrimaryActiveGem(group)
	if g then
		if g.gemData and g.gemData.name and #g.gemData.name > 0 then return g.gemData.name end
		if g.nameSpec and #g.nameSpec > 0 then return g.nameSpec end
		local ge = M.getPrimaryGrantedEffect(group, g)
		if ge and ge.name then return ge.name end
	end
	return (group and group.label) or "Unknown"
end

local function isWeaponAmmoDisabled(item)
	if not item then return false end
	if item.baseName == "Trarthan Cannon" then return true end
	return (item.raw or ""):find("Cannot load or fire Ammunition", 1, true) ~= nil
end

-- Heat builds up on the crossbow while a skill such as Rapid Shot fires, one per shot, and skills like Incendiary Shot
-- spend 5 of it. PoB does not model it, so it stays off while the export is checked against PoB's own numbers.
local heatModelled = false
local function hasHeatSource(env)
	local ws = env.weaponSet or 1
	local slot = build.itemsTab.slots[ws == 2 and "Weapon 1 Swap" or "Weapon 1"]
	if isWeaponAmmoDisabled(slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil) then return false end
	for _, skill in ipairs(env.player.activeSkillList or {}) do
		if not (skill.socketGroup and skill.socketGroup["set" .. ws] == false) then
			for _, ss in ipairs(skill.activeEffect.grantedEffect.statSets or {}) do
				if findInArray(ss.stats or {}, "maximum_number_of_crossbow_heat_stacks") then return true end
			end
		end
	end
	return false
end

local function patchHeat()
	local calcs = getCalcs()
	if calcs._pobCoreWrappedHeat then return end
	local origInitEnv = calcs.initEnv
	calcs.initEnv = function(b, mode, ...)
		local results = { origInitEnv(b, mode, ...) }
		local env = results[1]
		-- The game's skill window (CALCS mode, see hideoutPanel) knows no Heat
		if heatModelled and mode ~= "CALCS" and env and env.player and hasHeatSource(env) then
			env.modDB:NewMod("Condition:HeatConsumed", "FLAG", true, "Heat")
		end
		return unpack(results, 1, 4)
	end
	calcs._pobCoreWrappedHeat = true
end

local function isGemlingOilIgniteCandidate()
	local hasOilGrenade, hasIncendiary = false, false
	local spiritAmbiguous = false
	local oilGroup, berserkGroup, opGroup
	for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
		if isGroupInUse(group) then
			local gName = M.getGroupSkillName(group)
			if gName == "Oil Grenade" then
				hasOilGrenade = true
				oilGroup = group
			elseif gName == "Incendiary Shot" then
				hasIncendiary = true
			elseif gName == "Berserk" then
				berserkGroup = group
			elseif gName == "Overwhelming Presence" then
				opGroup = group
			end
		end
	end
	if not (hasOilGrenade and hasIncendiary) then return false end
	local w1Slot = build.itemsTab.slots["Weapon 1"]
	local w1SwapSlot = build.itemsTab.slots["Weapon 1 Swap"]
	local w1Item = w1Slot and w1Slot.selItemId > 0 and build.itemsTab.items[w1Slot.selItemId] or nil
	local w1SwapItem = w1SwapSlot and w1SwapSlot.selItemId > 0 and build.itemsTab.items[w1SwapSlot.selItemId] or nil
	if not (w1Item and isWeaponAmmoDisabled(w1Item) and w1SwapItem and w1SwapItem.type == "Crossbow") then
		return false
	end
	if oilGroup and oilGroup.set1 ~= false and oilGroup.set2 ~= false then spiritAmbiguous = true end
	if berserkGroup and berserkGroup.set1 ~= false and berserkGroup.set2 ~= false then spiritAmbiguous = true end
	if opGroup and opGroup.set1 ~= false and opGroup.set2 ~= false then spiritAmbiguous = true end
	return true, spiritAmbiguous
end

local GEMLING_OIL_IGNITE_LOCKS = {
	["Oil Grenade"] = { set1 = true, set2 = false },
	["Berserk"] = { set1 = true, set2 = false },
	["Overwhelming Presence"] = { set1 = false, set2 = true },
	["Incendiary Shot"] = { set1 = false, set2 = true },
	["Emergency Reload"] = { set1 = false, set2 = true },
	["Eternal Rage"] = { set1 = true, set2 = true },
	["Time of Need"] = { set1 = true, set2 = true },
	["Virtuous Barrier"] = { set1 = true, set2 = true },
}

-- Share of a Merging shot's fragments that reach the target (options.fragmentsHitPct); set by applyProfile
local fragmentsHit = 1

local function mergedFragments(projCount, doubleChance)
	return math.max(projCount * fragmentsHit, 1) * (1 + (doubleChance or 0) / 100)
end

local function detectBuildTraits()
	local hasRage, hasPresence = false, false
	for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
		if group.enabled ~= false then
			for _, g in ipairs(group.gemList or {}) do
				local n = (g.nameSpec or (g.gemData and g.gemData.name) or ""):lower()
				if n == "eternal rage" or n == "berserk" or n == "raging cry" or n:match("^rage") then
					hasRage = true
				elseif n == "overwhelming presence" then
					hasPresence = true
				end
			end
		end
	end
	for _, slot in pairs(build.itemsTab.slots or {}) do
		if slot.selItemId and slot.selItemId > 0 then
			local item = build.itemsTab.items[slot.selItemId]
			if item and item.raw then
				if item.raw:lower():find("in your presence") then hasPresence = true end
				if item.raw:lower():find("maximum rage") or item.raw:lower():find("gain %d+ rage") then hasRage = true end
			end
		end
	end
	return { hasRage = hasRage, hasPresence = hasPresence }
end

-- options.target = "neutral": the same target for every build, so that builds and archetypes can be compared.
-- It counts as a boss (EHP and "against Unique enemies" stay as they are) but has nothing that lowers damage.
local NEUTRAL_TARGET = {
	enemyIsBoss = "Pinnacle", enemyLevel = 82, enemyArmour = 0, enemyEvasion = 0, enemyBlockChance = 0, enemyPhysicalReduction = 0,
	enemyFireResist = 0, enemyColdResist = 0, enemyLightningResist = 0, enemyChaosResist = 0,
	multiplierRage = 100, conditionEnemyInPresence = true,
}

-- Conditions the player ticked in PoB before exporting: they still count, so a comparison has to mention them
local function exportedConditions(input)
	local labels, defaults, found = {}, {}, {}
	for _, opt in ipairs(LoadModule("Modules/ConfigOptions")) do
		if opt.var and opt.label then
			defaults[opt.var] = opt.defaultState
			labels[opt.var] = StripEscapes(opt.label):gsub("[:?]%s*$", "")
		end
	end
	for var, value in pairs(input) do
		local counts = value == true or (type(value) == "number" and value ~= 0)
		if counts and labels[var] and value ~= defaults[var] and NEUTRAL_TARGET[var] == nil and var ~= "conditionEnemyIgnited"
			and (var:match("^condition") or var:match("^multiplier") or var:match("^use") or var:match("^override") or var:match("^buff")) then
			table.insert(found, value == true and labels[var] or (labels[var] .. " " .. value))
		end
	end
	table.sort(found)
	return found
end

function M.applyProfile(options)
	options = options or {}
	heatModelled = options.profile ~= "raw"
	patchHeat()
	fragmentsHit = math.min(math.max(tonumber(options.fragmentsHitPct) or 100, 1), 100) / 100
	if options.noCurses then
		-- Every rebuild of the config starts from an empty enemy mod list, so the immunity goes in after each one
		local origBuildModList = build.configTab.BuildModList
		build.configTab.BuildModList = function(self, ...)
			origBuildModList(self, ...)
			self.enemyModList:NewMod("Hexproof", "FLAG", true, "Config")
		end
	end
	local profileMode = options.profile or "auto"
	local meta = {
		requestedProfile = profileMode,
		appliedProfile = "none",
		appliedConfig = {},
		appliedSkillLocks = {},
	}

	do
		local input = build.configTab.configSets[build.configTab.activeConfigSetId].input
		meta.exportedConditions = exportedConditions(input)
		if options.target == "neutral" then
			for k, v in pairs(NEUTRAL_TARGET) do
				input[k] = v
				meta.appliedConfig[k] = v
			end
			input.conditionEnemyIgnited = nil -- decided below by what the build can do
			meta.target = "neutral"
		end
	end

	if profileMode ~= "raw" then
		local useGemlingPreset = false
		local reason = nil
		if profileMode == "gemling_oil_ignite" then
			useGemlingPreset = true
			reason = "gemling_oil_ignite (explicit)"
		elseif profileMode == "auto" then
			local okCand, ambiguous = isGemlingOilIgniteCandidate()
			if okCand and ambiguous then
				useGemlingPreset = true
				reason = "gemling_oil_ignite (auto-detected WS Spirit quirk)"
			elseif okCand then
				reason = "gemling_oil_ignite (already locked in XML)"
			end
		end

		if useGemlingPreset then
			meta.appliedProfile = reason
			for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
				if group.enabled ~= false and group.gemList and #group.gemList > 0 then
					local gName = M.getGroupSkillName(group)
					local lock = GEMLING_OIL_IGNITE_LOCKS[gName]
					if lock then
						group.set1 = lock.set1
						group.set2 = lock.set2
						group.set3 = false
						meta.appliedSkillLocks[gName] = { set1 = lock.set1, set2 = lock.set2 }
					end
				end
			end
		elseif reason then
			meta.appliedProfile = reason
		end

		if options.combatConfig ~= false then
			local cfgSet = build.configTab.configSets[build.configTab.activeConfigSetId]
			local traits = detectBuildTraits()
			if traits.hasRage and cfgSet.input.multiplierRage == nil then
				cfgSet.input.multiplierRage = 100
				meta.appliedConfig.multiplierRage = 100
			end
			if traits.hasPresence and cfgSet.input.conditionEnemyInPresence == nil then
				cfgSet.input.conditionEnemyInPresence = true
				meta.appliedConfig.conditionEnemyInPresence = true
			end
		end
	end

	-- Apply explicit caller skillSetLocks
	if type(options.skillSetLocks) == "table" then
		for key, lock in pairs(options.skillSetLocks) do
			for idx, group in ipairs(build.skillsTab.socketGroupList or {}) do
				local gName = M.getGroupSkillName(group)
				if tonumber(key) == idx or tostring(key) == gName then
					if lock.set1 ~= nil then group.set1 = lock.set1 end
					if lock.set2 ~= nil then group.set2 = lock.set2 end
					if lock.set3 ~= nil then group.set3 = lock.set3 end
					if lock.enabled ~= nil then group.enabled = lock.enabled end
					meta.appliedSkillLocks[gName] = { set1 = group.set1, set2 = group.set2, enabled = group.enabled }
				end
			end
		end
	end

	-- Apply explicit caller configInputs
	if type(options.configInputs) == "table" then
		local cfgSet = build.configTab.configSets[build.configTab.activeConfigSetId]
		for k, v in pairs(options.configInputs) do
			cfgSet.input[k] = v
			meta.appliedConfig[k] = v
		end
	end

	build.configTab:BuildModList()
	build.calcsTab:BuildOutput()

	-- Auto-detect Ignite builds and set conditionEnemyIgnited after initial build pass
	if profileMode ~= "raw" and options.combatConfig ~= false then
		local cfgSet = build.configTab.configSets[build.configTab.activeConfigSetId]
		if cfgSet.input.conditionEnemyIgnited == nil then
			local hasIgniteCapable = false
			for idx, group in ipairs(build.skillsTab.socketGroupList or {}) do
				if group.source ~= "Default Attack" and isGroupInUse(group) then
					local ag = M.getGroupPrimaryActiveGem(group)
					local ge = M.getPrimaryGrantedEffect(group, ag)
					if ge and not ge.support and ge.statSets and ge.statSets[1] and not (ge.skillTypes and (ge.skillTypes[SkillType.Buff] or ge.skillTypes[SkillType.Aura] or ge.skillTypes[SkillType.Curse])) then
						local ws = (group.set2 ~= false and group.set1 == false) and 2 or 1
						local ok, env = pcall(getCalcs().initEnv, build, "MAIN", { mainSocketGroup = idx, weaponSet = ws })
						if ok and env then
							pcall(getCalcs().perform, env, true)
							local out = env.player and env.player.output or {}
							if (out.IgniteDPS or 0) > 0 or (out.IgniteChanceOnHit or 0) > 0 then
								hasIgniteCapable = true
								break
							end
						end
					end
				end
			end
			if hasIgniteCapable then
				cfgSet.input.conditionEnemyIgnited = true
				meta.appliedConfig.conditionEnemyIgnited = true
				build.configTab:BuildModList()
				build.calcsTab:BuildOutput()
			end
		end
	end

	return meta
end

function M.resolveSlot(slotKey)
	if not slotKey then return nil, false, nil end
	local sKey = tostring(slotKey)
	if build.itemsTab.slots[sKey] then
		local s = build.itemsTab.slots[sKey]
		return s, s.nodeId ~= nil, s.nodeId
	end
	local nodeStr = sKey:match("^[Jj]ewel%s+(%d+)$") or sKey:match("^[Ss]ocket%s+(%d+)$") or sKey:match("^(%d+)$")
	if nodeStr then
		local nid = tonumber(nodeStr)
		if build.itemsTab.sockets and build.itemsTab.sockets[nid] then
			return build.itemsTab.sockets[nid], true, nid
		end
	end
	-- Also check Jewel socket by substring or label
	for nid, slot in pairs(build.itemsTab.sockets or {}) do
		if slot.slotName == sKey or slot.label == sKey then
			return slot, true, nid
		end
	end
	return nil, false, nil
end

function M.collectEquippedSlots()
	local list = {}
	for _, slotName in ipairs(REGULAR_SLOTS) do
		local slot = build.itemsTab.slots[slotName]
		if slot and slot.selItemId and slot.selItemId > 0 then
			local item = build.itemsTab.items[slot.selItemId]
			if item then
				table.insert(list, {
					slotName = slotName,
					slot = slot,
					item = item,
					isJewel = false,
				})
			end
		end
	end
	for _, nodeId in ipairs(build.itemsTab.activeSocketList or {}) do
		local slot = build.itemsTab.sockets[nodeId]
		if slot and slot.selItemId and slot.selItemId > 0 then
			local item = build.itemsTab.items[slot.selItemId]
			if item then
				table.insert(list, {
					slotName = slot.slotName,
					slot = slot,
					item = item,
					isJewel = true,
					nodeId = nodeId,
				})
			end
		end
	end
	return list
end

local function patchRawWithRunes(rawText, runesList)
	if not runesList then return rawText end
	local removedEnchantRunes = 0
	local kept = {}
	for line in (rawText .. "\n"):gmatch("([^\n]*)\n") do
		if line:match("^%{enchant%}%{rune%}") then
			removedEnchantRunes = removedEnchantRunes + 1
		elseif not line:match("^Rune:") then
			table.insert(kept, line)
		end
	end
	local hasSocketsLine = false
	for _, l in ipairs(kept) do
		if l:match("^Sockets:") then
			hasSocketsLine = true
			break
		end
	end
	if not hasSocketsLine and #runesList > 0 then return rawText end

	local patched = {}
	local inserted = false
	for _, line in ipairs(kept) do
		local impNum = line:match("^Implicits:%s*(%d+)")
		if impNum and removedEnchantRunes > 0 then
			table.insert(patched, "Implicits: " .. tostring(math.max(0, tonumber(impNum) - removedEnchantRunes)))
		else
			table.insert(patched, line)
			if not inserted and line:match("^Sockets:") and #runesList > 0 then
				inserted = true
				for _, rName in ipairs(runesList) do
					table.insert(patched, "Rune: " .. tostring(rName))
				end
			end
		end
	end
	return table.concat(patched, "\n")
end

-- Best plain rune per attribute and resistance that can go into this base: { cold = { name =, value = }, ... }
local RUNE_STATS = {
	strength = "^%+(%d+) to Strength$", dexterity = "^%+(%d+) to Dexterity$", intelligence = "^%+(%d+) to Intelligence$",
	fire = "^%+(%d+)%% to Fire Resistance$", cold = "^%+(%d+)%% to Cold Resistance$", lightning = "^%+(%d+)%% to Lightning Resistance$",
}
function M.repairRunes(item, level)
	local best = {}
	if not (item and item.base and item.base.tags and item.base.tags.armour) then return best end
	for name, bySlot in pairs(build.data.itemMods.Runes or {}) do
		local rune = bySlot.armour
		if rune and rune.type == "Rune" and not rune.limit and #rune == 1 and (rune.levelReq or 0) <= level then
			for stat, pattern in pairs(RUNE_STATS) do
				local value = tonumber(rune[1]:match(pattern))
				if value and (not best[stat] or value > best[stat].value or (value == best[stat].value and name < best[stat].name)) then
					best[stat] = { name = name, value = value }
				end
			end
		end
	end
	return best
end

local function resolveCatalystIndex(nameOrIdx)
	if tonumber(nameOrIdx) then
		local idx = tonumber(nameOrIdx)
		if idx >= 1 and idx <= #CATALYST_NAMES then return idx end
		return nil
	end
	local needle = trim(tostring(nameOrIdx or "")):lower():gsub("%s*%b()", "")
	if needle == "" or needle == "none" or needle == "0" then return 0 end
	for idx, cname in ipairs(CATALYST_NAMES) do
		local cl = cname:lower()
		if cl == needle or cl:sub(1, #needle) == needle or cl:find(needle, 1, true) then
			return idx
		end
	end
	return nil
end

function M.findGemDataByName(gemName, wantSupport)
	if not gemName or #trim(gemName) == 0 then return nil, nil end
	local needle = trim(gemName):lower()
	local bestId, bestData = nil, nil
	local partial = {}
	for gemId, gemData in pairs(build.data.gems or {}) do
		local ge = gemData.grantedEffect
		if ge and not ge.hidden and not ge.fromItem and not ge.fromTree and not gemData.uniqueTriggered then
			local isSup = ge.support == true
			if wantSupport == nil or isSup == wantSupport then
				local gn = (gemData.name or ""):lower()
				if gn == needle then
					return gemId, gemData
				end
				if gn:find(needle, 1, true) then
					bestId, bestData = gemId, gemData
					partial[gemData.name] = true
				end
			end
		end
	end
	-- A partial name only counts when it can mean exactly one gem
	local names = {}
	for n in pairs(partial) do table.insert(names, n) end
	table.sort(names)
	if #names == 1 then return bestId, bestData end
	return nil, nil, names
end

local function didYouMean(names)
	if not names or #names == 0 then return "" end
	return " (did you mean: " .. table.concat(names, ", ", 1, math.min(6, #names)) .. "?)"
end

local MAX_SUPPORTS = 5
local function countSupports(group)
	local n = 0
	for _, g in ipairs(group.gemList or {}) do
		local ge = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
		if ge and ge.support and g.enabled ~= false then n = n + 1 end
	end
	return n
end

local function findNotableByName(name)
	local needle = trim(name):lower()
	for _, node in pairs(build.spec.tree.nodes) do
		if (node.type == "Notable" or node.type == "Keystone") and tostring(node.dn or ""):lower() == needle then
			return node
		end
	end
	return nil
end

local function findSocketGroup(spec)
	if spec.groupIndex and build.skillsTab.socketGroupList[spec.groupIndex] then
		return spec.groupIndex, build.skillsTab.socketGroupList[spec.groupIndex]
	end
	if spec.skillName then
		local target = trim(spec.skillName):lower()
		for idx, group in ipairs(build.skillsTab.socketGroupList or {}) do
			if group.enabled ~= false and M.getGroupSkillName(group):lower() == target then
				return idx, group
			end
		end
		for idx, group in ipairs(build.skillsTab.socketGroupList or {}) do
			if M.getGroupSkillName(group):lower() == target then
				return idx, group
			end
		end
	end
	return nil, nil
end

-- errors: part of the request could not be applied, so the result does not answer the question that was asked.
-- warnings: applied, but not free or not possible in game as is.
function M.applyMutations(mutations)
	local log = { applied = {}, warnings = {}, errors = {} }
	if not mutations then return log end
	local pointsBefore = build.spec:CountAllocNodes()
	local supportsBefore = {}
	for _, group in ipairs(build.skillsTab.socketGroupList or {}) do supportsBefore[group] = countSupports(group) end

	local function equipBuiltItem(slot, item)
		build.itemsTab:AddItem(item, true)
		slot:SetSelItemId(item.id)
		return item
	end

	-- 0. setTree first so newly allocated Jewel sockets can be populated in the same call
	if type(mutations.setTree) == "table" then
		local tSpec = mutations.setTree
		for _, nid in ipairs(tSpec.remove or {}) do
			local id = tonumber(nid)
			local node = id and build.spec.nodes[id]
			if node and node.alloc then
				node.alloc = false
				node.allocMode = 0
				build.spec.allocNodes[id] = nil
				table.insert(log.applied, "treeRem:" .. tostring(node.dn or id))
			end
		end
		for _, entry in ipairs(tSpec.add or {}) do
			local id = type(entry) == "table" and tonumber(entry.id) or tonumber(entry)
			local mode = type(entry) == "table" and tonumber(entry.allocMode) or 0
			local node = id and build.spec.nodes[id]
			if node then
				node.alloc = true
				node.allocMode = mode or 0
				build.spec.allocNodes[id] = node
				table.insert(log.applied, string.format("treeAdd:%s(ws%d)", tostring(node.dn or id), node.allocMode))
			else
				table.insert(log.errors, "Unknown tree nodeId: " .. tostring(id))
			end
		end
		for nid, mode in pairs(tSpec.setAllocMode or {}) do
			local id = tonumber(nid)
			local node = id and build.spec.allocNodes[id]
			if node then
				node.allocMode = tonumber(mode) or 0
				table.insert(log.applied, string.format("treeMode:%s->%d", tostring(node.dn or id), node.allocMode))
			end
		end
		build.itemsTab:UpdateSockets()
	end

	-- 1. unequipSlots
	for _, slotKey in ipairs(mutations.unequipSlots or {}) do
		local slot = M.resolveSlot(slotKey)
		if slot then
			slot:SetSelItemId(0)
			table.insert(log.applied, "unequip:" .. slot.slotName)
		else
			table.insert(log.errors, "Unknown slot for unequip: " .. tostring(slotKey))
		end
	end

	-- 2. replaceItems
	for _, spec in ipairs(mutations.replaceItems or {}) do
		local slot, isJewel = M.resolveSlot(spec.slotName)
		if not slot then
			table.insert(log.errors, "Unknown slot: " .. tostring(spec.slotName))
		else
			local prevItem = slot.selItemId and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
			local rawText = tostring(spec.rawText or "")
			if #trim(rawText) == 0 then
				slot:SetSelItemId(0)
				table.insert(log.applied, "clear:" .. slot.slotName)
			else
				local okFirst, tempItem = pcall(function() return new("Item"):Item(rawText) end)
				if not okFirst or not tempItem or not tempItem.base then
					table.insert(log.errors, "Failed to parse item for " .. slot.slotName)
				else
					local unparsed = {}
					for _, listName in ipairs({ "explicitModLines", "implicitModLines", "enchantModLines" }) do
						for _, ml in ipairs(tempItem[listName] or {}) do
							if ml.extra or #(ml.modList or {}) == 0 then table.insert(unparsed, (M.stripColors(ml.line or ""))) end
						end
					end
					if #unparsed > 0 then
						table.insert(log.warnings, "Mods on " .. slot.slotName .. " that PoB does not count: " .. table.concat(unparsed, "; "))
					end
					local finalRaw = rawText
					if spec.preserveRunes and prevItem and prevItem.runes and #prevItem.runes > 0 and not tempItem.corrupted and #(tempItem.sockets or {}) > 0 then
						local copyRunes = {}
						for i = 1, math.min(#(tempItem.sockets or {}), #prevItem.runes) do
							copyRunes[i] = prevItem.runes[i]
						end
						finalRaw = patchRawWithRunes(finalRaw, copyRunes)
					end
					local item = new("Item"):Item(finalRaw)
					local changed = false
					if spec.preserveAnoint and prevItem and slot.slotName == "Amulet" and not item.corrupted then
						local hasAnoint = false
						for _, ml in ipairs(item.enchantModLines or {}) do
							if (ml.line or ""):match("Allocates ") then hasAnoint = true break end
						end
						if not hasAnoint then
							for _, ml in ipairs(prevItem.enchantModLines or {}) do
								local txt = StripEscapes(tostring(ml.line or ""))
								if txt:match("^Allocates ") then
									item.enchantModLines = item.enchantModLines or {}
									table.insert(item.enchantModLines, { line = txt, enchant = true })
									changed = true
									break
								end
							end
						end
					end
					if spec.preserveCatalyst and prevItem and prevItem.catalyst and prevItem.catalyst > 0 and not item.corrupted and (not item.catalyst or item.catalyst == 0) then
						if slot.slotName == "Amulet" or slot.slotName:match("^Ring") or slot.slotName == "Belt" then
							item.catalyst = prevItem.catalyst
							item.catalystQuality = prevItem.catalystQuality or 20
							changed = true
						end
					end
					if changed then
						pcall(function() item:BuildAndParseRaw() end)
					end
					equipBuiltItem(slot, item)
					table.insert(log.applied, (isJewel and "jewel:" or "item:") .. slot.slotName .. " -> " .. (item.name or item.baseName))
				end
			end
		end
	end

	-- 3. setRunes
	for _, spec in ipairs(mutations.setRunes or {}) do
		local slot = M.resolveSlot(spec.slotName)
		local curItem = slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		if curItem then
			local raw = curItem.raw or ""
			local runes = spec.runes or {}
			for _, rName in ipairs(runes) do
				if rName ~= "None" and not build.data.itemMods.Runes[rName] then
					table.insert(log.errors, "Unknown rune: " .. tostring(rName))
				end
			end
			if not raw:find("Sockets:", 1, true) and #(spec.runes or {}) > 0 then
				raw = raw .. "\nSockets: " .. string.rep("S ", #runes):gsub("%s+$", "")
			elseif spec.sockets then
				local sockStr = string.rep("S ", spec.sockets):gsub("%s+$", "")
				if raw:find("Sockets:", 1, true) then
					raw = raw:gsub("Sockets:[^\n]*", "Sockets: " .. sockStr)
				else
					raw = raw .. "\nSockets: " .. sockStr
				end
			end
			local patchedRaw = patchRawWithRunes(raw, runes)
			local okR, newItem = pcall(function() return new("Item"):Item(patchedRaw) end)
			if okR and newItem and newItem.base then
				equipBuiltItem(slot, newItem)
				table.insert(log.applied, "runes:" .. slot.slotName)
			else
				table.insert(log.errors, "Failed setting runes on " .. slot.slotName)
			end
		else
			table.insert(log.errors, "No equipped item for setRunes in " .. tostring(spec.slotName))
		end
	end

	-- 4. setCatalyst
	for _, spec in ipairs(mutations.setCatalyst or {}) do
		local slot = M.resolveSlot(spec.slotName)
		local curItem = slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		if curItem then
			local catIdx = resolveCatalystIndex(spec.catalyst)
			local qual = tonumber(spec.quality)
			if qual == nil then qual = (catIdx == 0) and 0 or 20 end
			if catIdx == nil then
				table.insert(log.errors, "Unknown catalyst: " .. tostring(spec.catalyst))
			else
				local cloned = new("Item"):Item(curItem.raw)
				if catIdx == 0 or qual <= 0 then
					cloned.catalyst = nil
					cloned.catalystQuality = nil
				else
					cloned.catalyst = catIdx
					cloned.catalystQuality = qual
				end
				cloned:BuildAndParseRaw()
				equipBuiltItem(slot, cloned)
				table.insert(log.applied, string.format("catalyst:%s -> %s (%d%%)", slot.slotName, CATALYST_NAMES[catIdx] or "None", qual))
			end
		else
			table.insert(log.errors, "No equipped item for setCatalyst in " .. tostring(spec.slotName))
		end
	end

	-- 5. setAnoint
	for _, spec in ipairs(mutations.setAnoint or {}) do
		local slot = M.resolveSlot(spec.slotName or "Amulet")
		local curItem = slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		if curItem then
			local cloned = new("Item"):Item(curItem.raw)
			local newEnchants = {}
			for _, ml in ipairs(cloned.enchantModLines or {}) do
				if not StripEscapes(ml.line or ""):match("^Allocates ") then
					table.insert(newEnchants, ml)
				end
			end
			local notable = trim(spec.notable or "")
			local plain = notable:gsub("^Allocates%s+", "")
			local isNone = #notable == 0 or notable:lower() == "none"
			if not isNone and not findNotableByName(plain) then
				table.insert(log.errors, "Unknown notable for anoint: " .. plain)
				goto continueAnoint
			end
			if not isNone then
				local lineTxt = notable:match("^Allocates ") and notable or ("Allocates " .. notable)
				table.insert(newEnchants, { line = lineTxt, enchant = true })
			end
			cloned.enchantModLines = newEnchants
			cloned:BuildAndParseRaw()
			equipBuiltItem(slot, cloned)
			table.insert(log.applied, "anoint:" .. slot.slotName .. " -> " .. notable)
		else
			table.insert(log.errors, "No equipped item to anoint in " .. tostring(spec.slotName or "Amulet"))
		end
		::continueAnoint::
	end

	-- 6. setGems
	local touchedGroups = {}
	for _, spec in ipairs(mutations.setGems or {}) do
		local gIdx, group = findSocketGroup(spec)
		if not group then
			table.insert(log.errors, "Socket group not found for skill: " .. tostring(spec.skillName or spec.groupIndex))
		else
			if spec.set1 ~= nil then group.set1 = spec.set1 end
			if spec.set2 ~= nil then group.set2 = spec.set2 end
			if spec.set3 ~= nil then group.set3 = spec.set3 end
			if spec.enabled ~= nil then group.enabled = spec.enabled end
			if spec.includeInFullDPS ~= nil then group.includeInFullDPS = spec.includeInFullDPS end

			-- Mutate target gem level / quality / corruptLevel / enabled
			if spec.level ~= nil or spec.corruptLevel ~= nil or spec.quality ~= nil or spec.gemEnabled ~= nil then
				local targetGem = nil
				if spec.gemName then
					local gn = trim(spec.gemName):lower()
					for _, g in ipairs(group.gemList or {}) do
						local n = (g.nameSpec or (g.gemData and g.gemData.name) or ""):lower()
						if n == gn or n:find(gn, 1, true) then targetGem = g break end
					end
				else
					targetGem = M.getGroupPrimaryActiveGem(group)
				end
				if targetGem then
					if spec.level ~= nil then targetGem.level = tonumber(spec.level) end
					if spec.corruptLevel ~= nil then targetGem.corruptLevel = tonumber(spec.corruptLevel) end
					if spec.quality ~= nil then targetGem.quality = tonumber(spec.quality) end
					if spec.gemEnabled ~= nil then targetGem.enabled = spec.gemEnabled end
					table.insert(log.applied, "gemStat:" .. (targetGem.nameSpec or "?") .. " Lv" .. tostring((targetGem.level or 1) + (targetGem.corruptLevel or 0)) .. " Q" .. tostring(targetGem.quality or 0))
				else
					table.insert(log.errors, "Gem not found inside group: " .. tostring(spec.gemName))
				end
			end

			-- Swap support 1-for-1
			if type(spec.swapSupport) == "table" then
				local fromName = trim(spec.swapSupport.from or ""):lower()
				local toId, toData, similar = M.findGemDataByName(spec.swapSupport.to, true)
				if not toData then
					table.insert(log.errors, "Replacement support not found: " .. tostring(spec.swapSupport.to) .. didYouMean(similar))
				else
					local replaced = false
					for idx, g in ipairs(group.gemList or {}) do
						local ge = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
						local n = (g.nameSpec or (g.gemData and g.gemData.name) or ""):lower()
						if ge and ge.support and (n == fromName or n:find(fromName, 1, true)) then
							group.gemList[idx] = {
								level = tonumber(spec.swapSupport.level) or toData.naturalMaxLevel or 1,
								corruptLevel = tonumber(spec.swapSupport.corruptLevel) or 0,
								quality = tonumber(spec.swapSupport.quality) or 0,
								count = 1,
								enabled = true,
								enableGlobal1 = true,
								enableGlobal2 = true,
								gemId = toId,
								nameSpec = toData.name,
								skillId = toData.grantedEffectId,
								gemData = toData,
								statSet = {},
								statSetCalcs = {},
							}
							replaced = true
							table.insert(log.applied, string.format("swapSupport:%s: %s -> %s", M.getGroupSkillName(group), g.nameSpec or fromName, toData.name))
							break
						end
					end
					if not replaced then
						table.insert(log.errors, "Support to replace not found in " .. M.getGroupSkillName(group) .. ": " .. tostring(spec.swapSupport.from))
					end
				end
			end

			-- Add support
			if type(spec.addSupport) == "table" or type(spec.addSupport) == "string" then
				local sObj = type(spec.addSupport) == "table" and spec.addSupport or { name = spec.addSupport }
				local toId, toData, similar = M.findGemDataByName(sObj.name, true)
				if toData then
					table.insert(group.gemList, {
						level = tonumber(sObj.level) or toData.naturalMaxLevel or 1,
						corruptLevel = tonumber(sObj.corruptLevel) or 0,
						quality = tonumber(sObj.quality) or 0,
						count = 1,
						enabled = true,
						enableGlobal1 = true,
						enableGlobal2 = true,
						gemId = toId,
						nameSpec = toData.name,
						skillId = toData.grantedEffectId,
						gemData = toData,
						statSet = {},
						statSetCalcs = {},
					})
					table.insert(log.applied, "addSupport:" .. M.getGroupSkillName(group) .. " +" .. toData.name)
				else
					table.insert(log.errors, "Support not found for addSupport: " .. tostring(sObj.name) .. didYouMean(similar))
				end
			end

			-- Remove support
			if spec.removeSupport then
				local rName = trim(spec.removeSupport):lower()
				local removed = false
				for idx = #(group.gemList or {}), 1, -1 do
					local g = group.gemList[idx]
					local ge = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
					local n = (g.nameSpec or (g.gemData and g.gemData.name) or ""):lower()
					if ge and ge.support and (n == rName or n:find(rName, 1, true)) then
						table.remove(group.gemList, idx)
						table.insert(log.applied, "removeSupport:" .. M.getGroupSkillName(group) .. " -" .. (g.nameSpec or rName))
						removed = true
						break
					end
				end
				if not removed then
					table.insert(log.errors, "Support to remove not found in " .. M.getGroupSkillName(group) .. ": " .. tostring(spec.removeSupport))
				end
			end

			touchedGroups[group] = true
		end
	end
	for group, _ in pairs(touchedGroups) do
		build.skillsTab:ProcessSocketGroup(group)
		local n = countSupports(group)
		if n > MAX_SUPPORTS and n > (supportsBefore[group] or 0) then
			table.insert(log.warnings, string.format("%s now has %d supports; a skill gem holds %d", M.getGroupSkillName(group), n, MAX_SUPPORTS))
		end
	end

	build.itemsTab:PopulateSlots()
	build.itemsTab:UpdateSockets()
	build.spec:BuildAllDependsAndPaths()
	build.configTab:BuildModList()
	build.calcsTab:BuildOutput()

	if type(mutations.setTree) == "table" then
		for _, entry in ipairs(mutations.setTree.add or {}) do
			local id = type(entry) == "table" and tonumber(entry.id) or tonumber(entry)
			local node = id and build.spec.nodes[id]
			if node and not build.spec.allocNodes[id] then
				table.insert(log.errors, string.format("%s (%d) is not connected to the tree; add its path too", tostring(node.dn), id))
			end
		end
		local extra = build.spec:CountAllocNodes() - pointsBefore
		if extra > 0 then
			table.insert(log.warnings, string.format("Uses %d more passive point%s than the baseline", extra, extra == 1 and "" or "s"))
		end
	end

	return log
end

local function extractWsDefenceSnapshot(out, reqs)
	local str = math.floor(out.Str or 0)
	local reqStr = math.floor(out.ReqStr or 0)
	local dex = math.floor(out.Dex or 0)
	local reqDex = math.floor(out.ReqDex or 0)
	local intStat = math.floor(out.Int or 0)
	local reqInt = math.floor(out.ReqInt or 0)
	return {
		Life = M.roundNum(out.Life or 0, 0),
		Mana = M.roundNum(out.Mana or 0, 0),
		ManaUnreserved = M.roundNum(out.ManaUnreserved or 0, 0),
		EnergyShield = M.roundNum(out.EnergyShield or 0, 0),
		Armour = M.roundNum(out.Armour or 0, 0),
		PhysicalDamageReduction = M.roundNum(out.PhysicalDamageReduction or 0, 1),
		Evasion = M.roundNum(out.Evasion or 0, 0),
		EvadeChance = M.roundNum(out.EvadeChance or 0, 1),
		BlockChance = M.roundNum(out.BlockChance or 0, 1),
		SpellBlockChance = M.roundNum(out.SpellBlockChance or 0, 1),
		Spirit = M.roundNum(out.Spirit or 0, 0),
		SpiritUnreserved = M.roundNum(out.SpiritUnreserved or 0, 0),
		Str = str, ReqStr = reqStr, StrSlack = str - reqStr,
		Dex = dex, ReqDex = reqDex, DexSlack = dex - reqDex,
		Int = intStat, ReqInt = reqInt, IntSlack = intStat - reqInt,
		FireResist = M.roundNum(out.FireResist or 0, 0),
		FireResistOverCap = M.roundNum(out.FireResistOverCap or 0, 0),
		ColdResist = M.roundNum(out.ColdResist or 0, 0),
		ColdResistOverCap = M.roundNum(out.ColdResistOverCap or 0, 0),
		LightningResist = M.roundNum(out.LightningResist or 0, 0),
		LightningResistOverCap = M.roundNum(out.LightningResistOverCap or 0, 0),
		ChaosResist = M.roundNum(out.ChaosResist or 0, 0),
		ChaosResistOverCap = M.roundNum(out.ChaosResistOverCap or 0, 0),
		LifeRegenRecovery = M.roundNum(out.LifeRegenRecovery or 0, 1),
		ManaRegenRecovery = M.roundNum(out.ManaRegenRecovery or 0, 1),
		TotalEHP = M.roundNum(out.TotalEHP or 0, 1),
		PhysicalMaximumHitTaken = M.roundNum(out.PhysicalMaximumHitTaken or 0, 0),
		FireMaximumHitTaken = M.roundNum(out.FireMaximumHitTaken or 0, 0),
		ColdMaximumHitTaken = M.roundNum(out.ColdMaximumHitTaken or 0, 0),
		LightningMaximumHitTaken = M.roundNum(out.LightningMaximumHitTaken or 0, 0),
		ChaosMaximumHitTaken = M.roundNum(out.ChaosMaximumHitTaken or 0, 0),
		EffectiveMovementSpeedMod = M.roundNum(out.EffectiveMovementSpeedMod or 1, 3),
		MaximumRage = M.roundNum(out.MaximumRage or 0, 0),
		minEleOvercap = math.min(
			math.floor(out.FireResistOverCap or 0),
			math.floor(out.ColdResistOverCap or 0),
			math.floor(out.LightningResistOverCap or 0)
		),
	}
end

local function computeGemColorSummary(env)
	local m = env and env.modDB and env.modDB.multipliers or {}
	local cond = env and env.modDB and env.modDB.conditions or {}
	local r = tonumber(m.RedSupportGems) or 0
	local g = tonumber(m.GreenSupportGems) or 0
	local b = tonumber(m.BlueSupportGems) or 0
	if r == 0 and g == 0 and b == 0 then
		-- Fallback scan if called in a context without setup multipliers
		for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
			if group.enabled ~= false then
				for _, gem in ipairs(group.gemList or {}) do
					local ge = gem.grantedEffect or (gem.gemData and gem.gemData.grantedEffect)
					if gem.enabled ~= false and ge and ge.support and not ge.hidden then
						if ge.color == 1 then r = r + 1
						elseif ge.color == 2 then g = g + 1
						elseif ge.color == 3 then b = b + 1 end
					end
				end
			end
		end
	end
	local dom = "None"
	local mx = math.max(r, g, b)
	if mx > 0 then
		if r == mx and r > g and r > b then dom = "Red"
		elseif g == mx and g > r and g > b then dom = "Green"
		elseif b == mx and b > r and b > g then dom = "Blue"
		else dom = "Tied" end
	end
	return {
		redSupports = r,
		greenSupports = g,
		blueSupports = b,
		dominantSupportColor = dom,
		majorityRed = cond.MajorityRedSocketedSupports == true or (r > g and r > b),
		mostNumerousRed = cond.MostNumerousRedSocketedSupports == true or (mx > 0 and r == mx),
		motes = env and env.virtuousMoteSkillCount or nil,
	}
end

local function getDoubleMergingChanceForWs(ws)
	local w1SlotName = (ws == 2) and "Weapon 1 Swap" or "Weapon 1"
	local w2SlotName = (ws == 2) and "Weapon 2 Swap" or "Weapon 2"
	local chance = 0
	for _, sn in ipairs({ w1SlotName, w2SlotName }) do
		local slot = build.itemsTab.slots[sn]
		local item = slot and slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		if item then
			local matchedInLines = false
			for _, listName in ipairs({ "implicitModLines", "explicitModLines", "enchantModLines", "runeModLines" }) do
				for _, ml in ipairs(item[listName] or {}) do
					local line = M.stripColors(ml.line or "")
					local lo, hi = line:match("%((%d+)%-(%d+)%)%%%s+chance to double Projectiles of Merging Skills")
					if lo and hi then
						local r = tonumber(ml.range) or 0.5
						chance = chance + math.floor(tonumber(lo) + (tonumber(hi) - tonumber(lo)) * r + 0.5)
						matchedInLines = true
					else
						local flat = line:match("(%d+)%%%s+chance to double Projectiles of Merging Skills")
						if flat then
							chance = chance + (tonumber(flat) or 0)
							matchedInLines = true
						end
					end
				end
			end
			if not matchedInLines and item.raw then
				for nStr in item.raw:gmatch("(%d+)%%%s+chance to double Projectiles of Merging Skills") do
					chance = chance + (tonumber(nStr) or 0)
				end
			end
		end
	end
	return math.min(chance, 100)
end

local function getConstantStatValue(statSet, statKey)
	if not statSet or not statSet.constantStats then return nil end
	for _, pair in ipairs(statSet.constantStats) do
		if pair[1] == statKey then return pair[2] end
	end
	return nil
end

local function computeEffectiveFireDotMult(env)
	local out = env and env.player and env.player.output or {}
	if out.IgniteEffMult and out.IgniteEffMult > 0 then
		return out.IgniteEffMult
	end
	if not env or not env.enemyDB then return 1 end
	local res = env.enemyDB:Sum("BASE", nil, "FireResist", "ElementalResist") or 0
	res = math.min(res, env.enemyDB:Override(nil, "FireResist") or math.huge)
	local takenInc = env.enemyDB:Sum("INC", nil, "DamageTaken", "DamageTakenOverTime", "FireDamageTaken", "FireDamageTakenOverTime", "ElementalDamageTaken") or 0
	local takenMore = env.enemyDB:More(nil, "DamageTaken", "DamageTakenOverTime", "FireDamageTaken", "FireDamageTakenOverTime", "ElementalDamageTaken") or 1
	return (1 - res / 100) * (1 + takenInc / 100) * takenMore
end

-- What the game itself can show for a skill while standing in the hideout: buffs on, no Rage, no enemy.
-- One fragment only for Merging skills, because the game's skill window does not add fragments together.
local evalSingleStatSet
local function hideoutPanel(gIdx, group, activeGem, ge, ssIdx, ws)
	local env = evalSingleStatSet(gIdx, group, activeGem, ge, ssIdx, ws, false, "BUFFED")
	local out = env and env.player and env.player.output
	if not out then return nil end
	local perIgnite = (out.IgniteDuration or 0) > 0 and (out.IgniteUnmitigatedDamage or 0) / out.IgniteDuration or 0
	-- Attacks keep the hit itself under the weapon; the top level only has the average after hit chance
	local hit = (out.TotalMax and out) or out.MainHand or out.OffHand or {}
	local panel = {
		AverageHit = M.roundNum(hit.AverageHit or 0, 0),
		MinHit = M.roundNum(hit.TotalMin or 0, 0),
		MaxHit = M.roundNum(hit.TotalMax or 0, 0),
		IgniteDPS = M.roundNum(perIgnite, 0), -- of one Ignite
		DotDPS = M.roundNum(out.TotalDot or 0, 0), -- the skill's own damage over time, ailments not included
	}
	return (panel.AverageHit > 0 or panel.IgniteDPS > 0 or panel.DotDPS > 0) and panel or nil
end

-- How many minions a skill fields. Persistent minions (skeletons, spectres, companions) reserve Spirit per
-- copy and have no summon limit, so PoB2 reports ActiveMinionLimit = 0 for them: use the gem's Count instead.
local function getMinionCount(out, ge, gem)
	local st = ge and ge.skillTypes or {}
	local limit = (out and out.ActiveMinionLimit) or 0
	if limit <= 0 or st[SkillType.HasReservation] then
		return math.max((gem and tonumber(gem.count)) or 1, 1)
	end
	return limit
end

-- Ignite DPS per point of stored Fire for the main skill of a performed env. Single source of truth for the
-- exact evaluation and the fast evaluator, so sweeps can never disagree on magnitude, "faster" or penetration.
local function computeBurnFactor(env, skillName)
	local out = env.player.output
	local ms = env.player.mainSkill
	local dotCfg = ms and ms.igniteCfg or { skillName = skillName, flags = ModFlag.Dot, keywordFlags = bor(KeywordFlag.Ignite, KeywordFlag.Ailment, KeywordFlag.FireDot) }
	local cfg = ms and ms.skillCfg or {}
	local skillModList = ms and ms.skillModList or env.player.modDB
	local enemyDB = env.enemyDB
	local burn = {
		magEffect = out.IgniteMagnitudeEffect or calcLib.mod(skillModList, dotCfg, "AilmentMagnitude"),
		effectMod = calcLib.mod(skillModList, dotCfg, "AilmentEffect"),
		rateMod = (calcLib.mod(skillModList, cfg, "IgniteFaster") + (enemyDB and enemyDB:Sum("INC", nil, "SelfIgniteFaster") or 0) / 100) / calcLib.mod(skillModList, cfg, "IgniteSlower"),
		effMult = computeEffectiveFireDotMult(env),
	}
	burn.active = (data.misc.IgnitePercentBase or 0.20) * burn.magEffect * burn.effectMod * burn.rateMod * burn.effMult
	return burn
end

-- Evaluate a single socketGroup and single statSet index on weapon set ws
function evalSingleStatSet(gIdx, group, activeGem, ge, ssIdx, ws, suppressNoHitDamage, buffMode)
	local ss = ge.statSets and ge.statSets[ssIdx]
	if not ss then return nil end

	local origSS = activeGem.statSet and activeGem.statSet[ge.id]
	local origSSC = activeGem.statSetCalcs and activeGem.statSetCalcs[ge.id]
	activeGem.statSet = activeGem.statSet or {}
	activeGem.statSetCalcs = activeGem.statSetCalcs or {}

	local removedNoHit = false
	local removedPos = nil
	if suppressNoHitDamage and ss.stats then
		local idx = findInArray(ss.stats, "display_statset_no_hit_damage")
		if idx then
			table.remove(ss.stats, idx)
			removedNoHit = true
			removedPos = idx
		end
	end

	local origBuffMode = build.calcsTab.input.misc_buffMode
	local ok, resOrErr = xpcall(function()
		activeGem.statSet[ge.id] = ssIdx
		activeGem.statSetCalcs[ge.id] = ssIdx
		build.skillsTab:ProcessSocketGroup(group)
		-- PoB2 reads the buff mode (see the Calcs tab) only in CALCS mode; MAIN is always "Effective DPS"
		build.calcsTab.input.misc_buffMode = buffMode or origBuffMode
		local env = getCalcs().initEnv(build, buffMode and "CALCS" or "MAIN", { mainSocketGroup = gIdx, weaponSet = ws })
		getCalcs().perform(env, true)
		return env
	end, debug.traceback)

	-- Always restore statSet & stats unconditionally
	build.calcsTab.input.misc_buffMode = origBuffMode
	if removedNoHit then
		table.insert(ss.stats, removedPos, "display_statset_no_hit_damage")
	end
	activeGem.statSet[ge.id] = origSS
	activeGem.statSetCalcs[ge.id] = origSSC
	build.skillsTab:ProcessSocketGroup(group)

	if not ok then
		return nil, resOrErr
	end
	return resOrErr, nil
end

-- "Buff Empowers bolts with x% more damage": PoB has no use for this stat. The reload fills every clip whichever set is
-- in hand, so it counts for any bolt skill (not grenades). It lasts seconds of a long cooldown: only combos count it.
local EMERGENCY_RELOAD_STAT = "emergency_reload_damage_+%_final"
local function emergencyReloadPct(env, ge)
	local types = ge and ge.skillTypes
	if not types or not types[SkillType.CrossbowSkill] or types[SkillType.Grenade] then return 0 end
	local best = 0
	for _, skill in ipairs(env.player.activeSkillList or {}) do
		local effect = skill.activeEffect
		if effect.grantedEffect.id == "EmergencyReloadPlayer" then
			local stats = calcLib.buildSkillInstanceStats(effect, effect.grantedEffect, effect.grantedEffect.statSets[1])
			best = math.max(best, stats[EMERGENCY_RELOAD_STAT] or 0)
		end
	end
	return best
end

function M.checkDualSetBreaks(ws1, ws2, baseState)
	local breaks = {}
	local baseWs1 = baseState and baseState.ws1
	local baseWs2 = baseState and baseState.ws2
	for _, pair in ipairs({
		{ label = "WS1", snap = ws1, base = baseWs1 },
		{ label = "WS2", snap = ws2, base = baseWs2 },
	}) do
		local s = pair.snap
		local b = pair.base
		if s then
			if (s.Str or 0) < (s.ReqStr or 0) then
				table.insert(breaks, string.format("[%s] Str %d/%d", pair.label, s.Str, s.ReqStr))
			end
			if (s.Dex or 0) < (s.ReqDex or 0) then
				table.insert(breaks, string.format("[%s] Dex %d/%d", pair.label, s.Dex, s.ReqDex))
			end
			if (s.Int or 0) < (s.ReqInt or 0) then
				table.insert(breaks, string.format("[%s] Int %d/%d", pair.label, s.Int, s.ReqInt))
			end
			if (s.SpiritUnreserved or 0) < 0 then
				table.insert(breaks, string.format("[%s] Spirit %d", pair.label, s.SpiritUnreserved))
			end
			local checkFireCap = (not b) or ((b.FireResist or 0) >= 75)
			local checkColdCap = (not b) or ((b.ColdResist or 0) >= 75)
			local checkLightCap = (not b) or ((b.LightningResist or 0) >= 75)
			if checkFireCap and (s.FireResist or 0) < 75 then
				table.insert(breaks, string.format("[%s] FireRes %d%%", pair.label, s.FireResist))
			end
			if checkColdCap and (s.ColdResist or 0) < 75 then
				table.insert(breaks, string.format("[%s] ColdRes %d%%", pair.label, s.ColdResist))
			end
			if checkLightCap and (s.LightningResist or 0) < 75 then
				table.insert(breaks, string.format("[%s] LightRes %d%%", pair.label, s.LightningResist))
			end
		end
	end
	return breaks
end

function M.scanItemWarnings()
	local warnings = {}
	for _, entry in ipairs(M.collectEquippedSlots()) do
		local item = entry.item
		local notes = {}
		if item.rarity == "RARE" then
			local raw = item.raw or ""
			local emptyP, emptyS = 0, 0
			for _ in raw:gmatch("Prefix: None") do emptyP = emptyP + 1 end
			for _ in raw:gmatch("Suffix: None") do emptyS = emptyS + 1 end
			if emptyP > 0 then table.insert(notes, string.format("%d Open Prefix", emptyP)) end
			if emptyS > 0 then table.insert(notes, string.format("%d Open Suffix", emptyS)) end
			local maxMods = entry.isJewel and 4 or 6
			if emptyP == 0 and emptyS == 0 and #(item.explicitModLines or {}) < maxMods then
				table.insert(notes, string.format("Only %d/%d explicit mods", #(item.explicitModLines or {}), maxMods))
			end
		end
		local unparsed = {}
		local function checkLines(lines)
			for _, ml in ipairs(lines or {}) do
				local text = M.stripColors(ml.line or "")
				if #text > 0 and not text:match("^Allocates ") and not text:find("chance to double Projectiles of Merging Skills", 1, true) then
					if ml.extra or #(ml.modList or {}) == 0 then
						table.insert(unparsed, text)
					end
				end
			end
		end
		checkLines(item.implicitModLines)
		checkLines(item.explicitModLines)
		checkLines(item.enchantModLines)
		checkLines(item.runeModLines)
		if #unparsed > 0 then
			table.insert(notes, "Unparsed: " .. table.concat(unparsed, " | "))
		end
		if #notes > 0 then
			table.insert(warnings, {
				slotName = entry.slotName,
				itemName = item.name or item.baseName,
				notes = notes,
				summary = table.concat(notes, "; "),
			})
		end
	end
	return warnings
end

-- Read a named metric from one evaluated statSet row (see evaluateBuildState).
local function getRowMetric(ss, name)
	if name == "MinionCombinedDPS" then return ss.Minion and ss.Minion.CombinedDPS or 0 end
	local val = ss[name] or (ss.Minion and ss.Minion[name]) or 0
	-- PoB2 omits With<Ailment>DPS when the ailment cannot be inflicted; the hit damage is still there.
	if val == 0 and name:match("^With%u%l+DPS$") then val = ss.CombinedDPS or 0 end
	return val
end

-- Estimated DPS of one part of a skill. For a skill without a rate of its own (perUse) PoB2 files the damage of a
-- single use under CombinedDPS, so only its TotalDPS and damage over time are "per second".
local function rowEstimate(ss)
	if ss.Minion and (ss.Minion.CombinedDPS or 0) > 0 then return ss.Minion.CombinedDPS end
	-- The hit of such a part is only worked out to know the strength of the oil; in the game it does not hit
	if ss.noHit then return 0 end
	if ss.perUse then
		if (ss.TotalDPS or 0) > 0 then return ss.TotalDPS + (ss.TotalDotDPS or 0) end
		-- Triggered at an unknown rate: neither the hit nor the ailments it leaves have a DPS, a lasting effect has
		local own = (ss.TotalDotDPS or 0) - (ss.IgniteDPS or 0) - (ss.BleedDPS or 0) - (ss.PoisonDPS or 0)
		return own > 0.5 and own or 0
	end
	return math.max(ss.WithIgniteDPS or 0, ss.WithBleedDPS or 0, ss.WithPoisonDPS or 0, ss.MergedTotalDPS or 0,
		ss.MergedWithIgniteDPS or 0, ss.TotalDotDPS or 0, ss.CombinedDPS or 0, ss.TotalDPS or 0)
end

-- Ranks skills, their parts and the weapon sets they can be used with: the damage of one use counts only as a tie-break
local function rowScore(ss)
	local estimate = rowEstimate(ss)
	return estimate > 0 and estimate or (ss.CombinedDPS or 0) * 1e-6
end

-- Merged projectiles are one hit, so they light one Ignite that is as many times stronger
local function mergedWithIgnite(out, merged)
	return (out.TotalDPS or 0) * merged + math.min((out.IgniteDPS or 0) * merged, data.misc.DotDpsCap or 35000000)
end

-- initEnv for a weapon set's defence snapshot. When the main socket group is used by the OTHER weapon set
-- (e.g. a skill enabled on both sets resolves to set 1), PoB2 swaps that group's skills in activeSkillList for
-- the other set's versions but leaves env.player.mainSkill on the discarded instance, which perform() never
-- prepares (minion skills then crash on a nil minion.modDB). Point mainSkill at the live equivalent.
local function initDefenceEnv(groupIdx, ws)
	local env = getCalcs().initEnv(build, "MAIN", { mainSocketGroup = groupIdx, weaponSet = ws })
	local player = env.player
	local main = player.mainSkill
	if not main or findInArray(player.activeSkillList, main) then return env end
	local mainGe = main.activeEffect and main.activeEffect.grantedEffect
	local sameGroup = nil
	for _, skill in ipairs(player.activeSkillList) do
		if skill.socketGroup and skill.socketGroup == main.socketGroup then
			if skill.activeEffect.grantedEffect == mainGe then
				player.mainSkill = skill
				return env
			end
			sameGroup = sameGroup or skill
		end
	end
	if sameGroup then
		player.mainSkill = sameGroup
	else
		table.insert(player.activeSkillList, main)
	end
	return env
end

-- Stats that PoB ignores but the combo calculation in this file uses
local USED_BY_COMBO = {
	[EMERGENCY_RELOAD_STAT] = true,
	["skill_main_hand_total_attack_fire_damage_permyriad_to_add_as_unscalable_damage_to_oil_ground_ignite"] = true,
	["incendiary_shot_ignite_duration_+%_final_per_shotgun_pellet_hit"] = true,
}

-- A guess from the words of the line, only used to show the likely important ones first
local function mayAddDamage(line)
	local l = line:lower()
	if l:match("^take ") or l:match("slow magnitude") or l:match("prevented") or l:match("damage taken") or l:match("threshold") then return false end
	return (l:match("damage") or l:match("critical") or l:match("magnitude") or l:match("attack speed") or l:match("cast speed")
		or l:match("additional projectile") or l:match("extra projectile") or l:match("double projectiles") or l:match("penetrat")
		or l:match("ignite duration") or l:match("^intimidate")) ~= nil
end

-- What the build has but the figures leave out: lines PoB cannot read, and lines whose condition is not met.
-- PoB does not say which lines it reads and then never uses, so this list can be too short.
function M.uncounted(state)
	local unread, conditional, seen = {}, {}, {}
	local combo = state.combos and state.combos[1]
	local function add(list, kind, source, line)
		local text = M.stripColors(line):gsub("%s*\n%s*", " "):gsub("%s*%(Not supported in PoB yet%)", "")
		if text:match("^Used when") then return end -- when a charm goes off, not what it does
		local key = kind .. source .. text
		if #text == 0 or seen[key] then return end
		seen[key] = true
		table.insert(list, { kind = kind, source = source, text = text, damage = mayAddDamage(text) })
	end

	local envs = {}
	local function addEnv(gIdx, ws)
		if not gIdx or not build.skillsTab.socketGroupList[gIdx] then return end
		local env = initDefenceEnv(gIdx, ws)
		getCalcs().perform(env, true)
		table.insert(envs, { env = env, ws = ws })
	end
	if combo then
		addEnv(combo.setupGroupIndex, combo.setupWS)
		addEnv(combo.detonatorGroupIndex, combo.detonatorWS)
	else
		local pm = state.primaryMetric or {}
		for _, s in ipairs(state.skills or {}) do
			if s.groupIndex == (pm.groupIndex or state.bestSkillGroupIndex) then addEnv(s.groupIndex, s.ws) end
		end
	end

	-- "If you've Killed Recently" and the like: false for every skill that makes the main figure
	local function conditionOff(modList, ws)
		local tried, met = false, false
		for _, e in ipairs(envs) do
			if not ws or ws == 0 or ws == e.ws then
				local cfg, off = e.env.player.mainSkill.skillCfg, false
				for _, mod in ipairs(modList) do
					for _, tag in ipairs(mod) do
						if (tag.type == "Condition" or tag.type == "ActorCondition") and tag.var and not tag.neg and not tag.var:find("{", 1, true)
							and (tag.type == "Condition" or tag.actor == "enemy") then
							local db = tag.type == "ActorCondition" and e.env.enemyDB or e.env.player.mainSkill.skillModList
							if not db:GetCondition(tag.var, cfg) then off = true end
						end
					end
				end
				tried = true
				if not off then met = true end
			end
		end
		return tried and not met
	end

	for _, node in pairs(build.spec.allocNodes or {}) do
		local kind = node.isQuestReward and "quest" or node.ascendancyName and "ascendancy" or "passive"
		for i, line in ipairs(node.sd or {}) do
			local m = node.mods and node.mods[i]
			if m and not m.combined then
				if not m.list or m.extra then add(unread, kind, node.dn, line)
				elseif conditionOff(m.list, node.allocMode) then add(conditional, kind, node.dn, line) end
			end
		end
	end

	for _, entry in ipairs(M.collectEquippedSlots()) do
		local item = entry.item
		local ws = entry.slotName:match("^Weapon %d Swap$") and 2 or entry.slotName:match("^Weapon %d$") and 1 or nil
		for _, listName in ipairs({ "enchantModLines", "implicitModLines", "explicitModLines", "runeModLines" }) do
			for _, ml in ipairs(item[listName] or {}) do
				if item:CheckModLineVariant(ml) then
					local ok, shown = pcall(itemLib.formatModLine, ml)
					local line, source = (ok and shown) or ml.line or "", item.title or item.name or item.baseName
					if ml.extra or #(ml.modList or {}) == 0 then
						-- getDoubleMergingChanceForWs reads this one
						if not line:find("double Projectiles of Merging Skills", 1, true) then add(unread, "item", source, line) end
					elseif conditionOff(ml.modList, ws) then add(conditional, "item", source, line) end
				end
			end
		end
	end

	local heat = false
	for _, e in ipairs(envs) do
		if e.env.modDB:GetCondition("HeatConsumed") then heat = true end
	end
	for _, e in ipairs(envs) do
		for _, skill in ipairs(e.env.player.activeSkillList or {}) do
			-- "Load X" is the ammunition half of the crossbow skill X and repeats its supports
			local skillName = skill.activeEffect.grantedEffect.name:gsub("^Load ", "")
			for _, effect in ipairs(skill.effectList or {}) do
				local ge = effect.grantedEffect
				local source = ge == skill.activeEffect.grantedEffect and skillName or (skillName .. " + " .. ge.name)
				for _, ss in ipairs(ge.statSets or {}) do
					local instance = { level = effect.level or 1, quality = effect.quality or 0, actorLevel = effect.actorLevel }
					local okStats, stats = pcall(calcLib.buildSkillInstanceStats, instance, ge, ss)
					local okLines, lines, statOf = pcall(build.data.describeStats, okStats and stats or {}, ss.statDescriptionScope, true)
					for _, line in ipairs(okLines and lines or {}) do
						local stat = statOf[line]
						if stat and stat:find("if_heat_is_consumed", 1, true) then
							if not heat then add(conditional, "gem", source, line) end
						elseif stat and not (heat and line:find("^Maximum %d+ Heat$")) and not ss.statMap[stat] and not (combo and USED_BY_COMBO[stat]) then
							add(unread, "gem", source, line)
						end
					end
				end
			end
		end
	end

	local function byImportance(a, b)
		if a.damage ~= b.damage then return a.damage end
		if a.source ~= b.source then return a.source < b.source end
		return a.text < b.text
	end
	table.sort(unread, byImportance)
	table.sort(conditional, byImportance)
	return { unread = unread, conditional = conditional }
end

-- True for bonus passives granted outside the tree (quest rewards, anoints): no edges, no points, not refundable.
function M.isFreeNode(node)
	return node.isFreeAllocate == true or #(node.linked or {}) == 0
end

-- Returns isValidWithout(remMap): true when removing the nodes in remMap (set of node objects) disconnects no
-- other allocated passive. Main nodes connect through Main only; WS1/WS2 nodes through Main or their own set.
-- Nodes already unreachable before the removal never count against a candidate.
function M.createTreeValidator()
	local function isRoot(n, remMap)
		if n.type == "ClassStart" or n.type == "AscendClassStart" or M.isFreeNode(n) then return true end
		for _, anchor in ipairs(n.intuitiveLeapLikesAffecting or {}) do
			if anchor.alloc and not remMap[anchor] then return true end
		end
		return false
	end

	local function findUnreachable(remMap)
		local unreachable = {}
		for mode = 0, 2 do
			local function usable(n)
				local m = n.allocMode or 0
				return n.alloc and not remMap[n] and (m == 0 or m == mode or n.type == "ClassStart")
			end
			local seen, queue = {}, {}
			for _, n in pairs(build.spec.allocNodes or {}) do
				if usable(n) and isRoot(n, remMap) then
					seen[n] = true
					queue[#queue + 1] = n
				end
			end
			local qi = 1
			while queue[qi] do
				for _, nb in ipairs(queue[qi].linked or {}) do
					if not seen[nb] and usable(nb) then
						seen[nb] = true
						queue[#queue + 1] = nb
					end
				end
				qi = qi + 1
			end
			for _, n in pairs(build.spec.allocNodes or {}) do
				if (n.allocMode or 0) == mode and not remMap[n] and not seen[n] and not n.ascendancyName and n.type ~= "Mastery" then
					unreachable[n] = true
				end
			end
		end
		return unreachable
	end

	local baseline = findUnreachable({})
	return function(remMap)
		for n in pairs(findUnreachable(remMap)) do
			if not baseline[n] then return false end
		end
		return true
	end
end

-- options.metricRef: a baseline's primaryMetric. The result then reports that same metric for that same
-- skill/statSet, so deltas always compare like with like. Pass it for every sweep over one build.
function M.evaluateBuildState(options)
	options = options or {}
	local metricRef = options.metricRef
	local fast = options.fast == true
	local baseState = options.baseState

	local allocTotal, mainCount, ws1Count, ws2Count = 0, 0, 0, 0
	for _, node in pairs(build.spec.allocNodes or {}) do
		if node.type ~= "ClassStart" and node.type ~= "AscendClassStart" and not node.ascendancyName then
			allocTotal = allocTotal + 1
			if node.allocMode == 1 then ws1Count = ws1Count + 1
			elseif node.allocMode == 2 then ws2Count = ws2Count + 1
			else mainCount = mainCount + 1 end
		end
	end

	-- Pick representative socket group for WS1 & WS2
	local repGroup1, repGroup2 = 1, 1
	for idx, group in ipairs(build.skillsTab.socketGroupList or {}) do
		if isGroupInUse(group) then
			if group.set1 ~= false and group.set2 == false then repGroup1 = idx end
			if group.set2 ~= false and group.set1 == false then repGroup2 = idx end
		end
	end

	local ws1, ws2, gemColors, breaks = nil, nil, nil, {}
	if not options.skipDefence then
		local env1 = initDefenceEnv(repGroup1, 1)
		-- The second argument skips EHP: "fast" must not, or every item would seem to cost 100% EHP
		getCalcs().perform(env1)
		ws1 = extractWsDefenceSnapshot(env1.player.output or {})

		local env2 = initDefenceEnv(repGroup2, 2)
		getCalcs().perform(env2)
		ws2 = extractWsDefenceSnapshot(env2.player.output or {})

		gemColors = computeGemColorSummary(env1)
		breaks = M.checkDualSetBreaks(ws1, ws2, baseState)
	end

	local w1Item = build.itemsTab.slots["Weapon 1"] and build.itemsTab.slots["Weapon 1"].selItemId > 0 and build.itemsTab.items[build.itemsTab.slots["Weapon 1"].selItemId] or nil
	local w1SwapItem = build.itemsTab.slots["Weapon 1 Swap"] and build.itemsTab.slots["Weapon 1 Swap"].selItemId > 0 and build.itemsTab.items[build.itemsTab.slots["Weapon 1 Swap"].selItemId] or nil
	local ws1NoAmmo = isWeaponAmmoDisabled(w1Item)
	local ws2NoAmmo = isWeaponAmmoDisabled(w1SwapItem)
	local doubleMerging1 = getDoubleMergingChanceForWs(1)
	local doubleMerging2 = getDoubleMergingChanceForWs(2)
	local w2SwapSlot = build.itemsTab.slots["Weapon 2 Swap"]
	local hasSecondSet = w1SwapItem ~= nil or (w2SwapSlot ~= nil and w2SwapSlot.selItemId > 0)

	-- Audit enabled active skills & all statSets
	local skills = {}
	local setupCandidates = {}
	local detonatorCandidates = {}
	local hitNonDetonatorSets = {}

	local filterIndices = options.skillGroupIndices
	local filterMap = nil
	if filterIndices then
		filterMap = {}
		for _, idx in ipairs(filterIndices) do filterMap[idx] = true end
		if metricRef then
			for _, key in ipairs({ "groupIndex", "setupGroupIndex", "detonatorGroupIndex" }) do
				if metricRef[key] then filterMap[metricRef[key]] = true end
			end
		end
	end

	for gIdx, group in ipairs(build.skillsTab.socketGroupList or {}) do
		if isGroupInUse(group) and (not filterMap or filterMap[gIdx]) then
			local activeGem = M.getGroupPrimaryActiveGem(group)
			local ge = M.getPrimaryGrantedEffect(group, activeGem)
			if ge and not ge.support then
				local skillName = M.getGroupSkillName(group)
				local effLevel = (activeGem.level or 1) + (activeGem.corruptLevel or 0)
				local quality = activeGem.quality or 0
				local ws, eitherSet = 1, false
				local wsLabel = build.skillsTab:GetSocketGroupWeaponSetLabel(group)
				if group.set2 ~= false and group.set1 == false then
					ws = 2
				elseif group.set1 ~= false and group.set2 == false then
					ws = 1
				elseif group.set1 ~= false and group.set2 ~= false then
					-- Check weapon restriction for crossbow bolts vs grenades
					local needsAmmo = ge.skillTypes and ge.skillTypes[SkillType.CrossbowSkill] and not ge.skillTypes[SkillType.Grenade]
					if needsAmmo and ws1NoAmmo and not ws2NoAmmo then ws = 2 else eitherSet = hasSecondSet end
				end

				local isBuffOrUtility = ge.skillTypes and (ge.skillTypes[SkillType.Aura] or ge.skillTypes[SkillType.Buff] or ge.skillTypes[SkillType.Curse] or ge.skillTypes[SkillType.Warcry])
				local isDefault = (group.source == "Default Attack")

				local statSetsOut, bestSetScore, problem = nil, -1, nil
				local numSS = #(ge.statSets or {})
				local chosenSet = ws
				-- A skill enabled in both weapon sets is used with the set that is stronger for it, and the figures say which
				local setsToTry = (eitherSet and not isDefault) and { 1, 2 } or { ws }
				for _, ws in ipairs((not fast or options.allStatSets or not isBuffOrUtility) and setsToTry or {}) do
					if isBuffOrUtility and bestSetScore == 0 then break end -- a buff that deals no damage in the first set
					local rows, setScore, setProblem = {}, 0, nil
					for ssIdx = 1, numSS do
						local ss = ge.statSets[ssIdx]
						local oilPermyriad = getConstantStatValue(ss, "skill_main_hand_total_attack_fire_damage_permyriad_to_add_as_unscalable_damage_to_oil_ground_ignite")
						local suppressNoHit = (oilPermyriad ~= nil and oilPermyriad > 0)
						local sEnv, sErr = evalSingleStatSet(gIdx, group, activeGem, ge, ssIdx, ws, suppressNoHit)
						if sEnv and sEnv.player and sEnv.player.output then
							local out = sEnv.player.output
							local ms = sEnv.player.mainSkill
							local dmChance = (ws == 2) and doubleMerging2 or doubleMerging1
							local isMerging = ge.skillTypes and ge.skillTypes[SkillType.Merging] == true
							local projCount = out.ProjectileCount or 1
							local mergedExpected = isMerging and mergedFragments(projCount, dmChance) or projCount
							local mergedMin = isMerging and mergedFragments(projCount) or projCount
							local mergedMax = isMerging and mergedFragments(projCount, dmChance > 0 and 100 or 0) or projCount

							local moreIgnDurPerPellet = getConstantStatValue(ss, "incendiary_shot_ignite_duration_+%_final_per_shotgun_pellet_hit") or 0
							local moreIgnDurMult = (isMerging and moreIgnDurPerPellet > 0) and (1 + (moreIgnDurPerPellet * mergedExpected) / 100) or 1
							local effIgniteDur = (out.IgniteDuration or 0) * moreIgnDurMult

							local minionOut = sEnv.minion and sEnv.minion.output or nil
							-- PoB returns nothing, not an error, for these: say so instead of showing a skill without damage
							if ge.skillTypes and ge.skillTypes[SkillType.CreatesMinion] and not minionOut then
								setProblem = { code = "minion" }
							elseif ms and ms.disableReason then
								setProblem = { code = "disabled", text = ms.disableReason }
							end
							local minionCount = minionOut and getMinionCount(out, ge, activeGem) or nil
							local ssRow = {
								statSetIndex = ssIdx,
								label = ss.label or ("Set " .. ssIdx),
								TotalDPS = M.roundNum(out.TotalDPS or 0, 2),
								CombinedDPS = M.roundNum(out.CombinedDPS or 0, 2),
								WithIgniteDPS = M.roundNum(out.WithIgniteDPS or 0, 2),
								WithBleedDPS = M.roundNum(out.WithBleedDPS or 0, 2),
								WithPoisonDPS = M.roundNum(out.WithPoisonDPS or 0, 2),
								IgniteDPS = M.roundNum(out.IgniteDPS or 0, 2),
								BleedDPS = M.roundNum(out.BleedDPS or 0, 2),
								PoisonDPS = M.roundNum(out.PoisonDPS or 0, 2),
								TotalDotDPS = M.roundNum(out.TotalDotDPS or 0, 2),
								AverageHit = M.roundNum(out.AverageHit or out.AverageDamage or 0, 2),
								AverageDamage = M.roundNum(out.AverageDamage or 0, 2),
								Speed = M.roundNum(out.Speed or 0, 3),
								Cooldown = M.roundNum(out.Cooldown or 0, 3),
								ReloadTime = M.roundNum(out.EffectiveReloadTime or out.ReloadTime or 0, 3),
								HitChance = M.roundNum(out.HitChance or 0, 1),
								CritChance = M.roundNum(out.CritChance or 0, 2),
								ProjectileCount = projCount,
								isMerging = isMerging,
								doubleMergingChance = isMerging and dmChance or 0,
								mergedProjectilesExpected = isMerging and M.roundNum(mergedExpected, 2) or projCount,
								mergedProjectilesMin = isMerging and mergedMin or nil,
								mergedProjectilesMax = isMerging and mergedMax or nil,
								MergedAverageHit = isMerging and M.roundNum((out.AverageHit or out.AverageDamage or 0) * mergedExpected, 2) or nil,
								MergedTotalDPS = isMerging and M.roundNum((out.TotalDPS or 0) * mergedExpected, 2) or nil,
								MergedWithIgniteDPS = isMerging and M.roundNum(mergedWithIgnite(out, mergedExpected), 2) or nil,
								AreaOfEffectRadiusMetres = M.roundNum(out.AreaOfEffectRadiusMetres or 0, 2),
								IgniteChance = M.roundNum(out.IgniteChancePerHit or out.IgniteChance or 0, 2),
								IgniteDuration = M.roundNum(out.IgniteDuration or 0, 2),
								EffectiveIgniteDuration = M.roundNum(effIgniteDur, 2),
								IgniteMagnitudeEffect = M.roundNum(out.IgniteMagnitudeEffect or 1, 3),
								IgniteEffMult = M.roundNum(computeEffectiveFireDotMult(sEnv), 4),
								FireStoredCombinedAvg = M.roundNum(out.FireStoredCombinedAvg or 0, 2),
								ManaCost = M.roundNum(out.ManaCost or 0, 0),
								SpiritCost = M.roundNum(out.SpiritCost or 0, 0),
								Minion = minionOut and {
									ActiveLimit = minionCount,
									TotalDPS = M.roundNum(minionOut.TotalDPS or 0, 2),
									CombinedDPS = M.roundNum((minionOut.CombinedDPS or minionOut.TotalDPS or 0) * minionCount, 2),
									SingleCombinedDPS = M.roundNum(minionOut.CombinedDPS or minionOut.TotalDPS or 0, 2),
									Life = M.roundNum(minionOut.Life or 0, 0),
								} or nil,
							}
							ssRow.perUse = (ms and ms.skillData and ms.skillData.showAverage) and true or nil
							ssRow.noHit = suppressNoHit or nil
							ssRow.EstimatedDPS = M.roundNum(rowEstimate(ssRow), 2)
							if options.hideoutPanel and not isDefault and not isBuffOrUtility and not suppressNoHit then
								ssRow.Hideout = hideoutPanel(gIdx, group, activeGem, ge, ssIdx, ws)
							end
							table.insert(rows, ssRow)

							if suppressNoHit then
								local fireStored = out.FireStoredCombinedAvg or 0
								table.insert(setupCandidates, {
									groupIndex = gIdx,
									skillName = skillName,
									statSetIndex = ssIdx,
									statSetLabel = ss.label or "Oil Ground",
									ws = ws,
									permyriad = oilPermyriad,
									fireStoredCombinedAvg = fireStored,
									unscalableFireAdded = fireStored * (oilPermyriad / 10000),
								})
							elseif not isDefault and not isBuffOrUtility then
								-- Inspect whether this skill is an Ignite detonator candidate
								local igniteCh = (out.IgniteChancePerHit or out.IgniteChance or 0)
								if igniteCh > 0 or (out.IgniteDPS or 0) > 0 then
									local burn = computeBurnFactor(sEnv, skillName)
									local magEffect, effectMod, rateMod, effMult = burn.magEffect, burn.effectMod, burn.rateMod, burn.effMult
									local activeBurnFactor = burn.active
									local reloadPct = emergencyReloadPct(sEnv, ge)
									local heatPct = sEnv.modDB:GetCondition("HeatConsumed") and getConstantStatValue(ss, "ignite_effect_+%_final_if_heat_is_consumed") or 0
									local singleFire = (out.FireStoredCombinedAvg or 0) * (1 + reloadPct / 100)
									local mergedFireExp = isMerging and (singleFire * mergedExpected) or singleFire
									local mergedFireMin = isMerging and (singleFire * mergedMin) or singleFire
									local mergedFireMax = isMerging and (singleFire * mergedMax) or singleFire
									table.insert(detonatorCandidates, {
										groupIndex = gIdx,
										skillName = skillName,
										statSetIndex = ssIdx,
										ws = ws,
										activeBurnFactor = activeBurnFactor,
										magEffect = magEffect,
										effectMod = effectMod,
										rateMod = rateMod,
										effMult = effMult,
										igniteDuration = effIgniteDur,
										igniteChance = igniteCh,
										isMerging = isMerging,
										projCount = projCount,
										mergedExpected = mergedExpected,
										mergedMax = mergedMax,
										singleFire = singleFire,
										reloadPct = reloadPct,
										heatPct = heatPct,
										detFireExpected = mergedFireExp,
										detFireMin = mergedFireMin,
										detFireMax = mergedFireMax,
									})
								end
								if not suppressNoHit then
									table.insert(hitNonDetonatorSets, {
										groupIndex = gIdx,
										skillName = skillName,
										statSetIndex = ssIdx,
										statSetLabel = ss.label or "Hit",
										ws = ws,
										fireStored = out.FireStoredCombinedAvg or 0,
										igniteChance = (out.IgniteChancePerHit or out.IgniteChance or 0),
										igniteDPS = out.IgniteDPS or 0,
									})
								end
							end
						elseif sErr then
							table.insert(rows, { statSetIndex = ssIdx, label = ss.label or ("Set " .. ssIdx), error = tostring(sErr) })
						end
					end
					for _, row in ipairs(rows) do setScore = math.max(setScore, rowScore(row)) end
					if setScore > bestSetScore then
						statSetsOut, bestSetScore, problem, chosenSet = rows, setScore, setProblem, ws
					end
				end
				ws = chosenSet
				statSetsOut = statSetsOut or {}

				local gemListOut = {}
				for _, g in ipairs(group.gemList or {}) do
					local gGe = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
					local isSup = gGe and gGe.support == true or false
					table.insert(gemListOut, {
						name = (g.gemData and g.gemData.name) or g.nameSpec or "?",
						level = g.level or 1,
						corruptLevel = g.corruptLevel or 0,
						effectiveLevel = (g.level or 1) + (g.corruptLevel or 0),
						quality = g.quality or 0,
						enabled = g.enabled ~= false,
						isSupport = isSup,
						color = gGe and gGe.color or nil,
					})
				end

				table.insert(skills, {
					groupIndex = gIdx,
					skillName = skillName,
					level = activeGem.level or 1,
					corruptLevel = activeGem.corruptLevel or 0,
					effectiveLevel = effLevel,
					quality = quality,
					ws = ws,
					weaponSetLabel = wsLabel,
					set1 = group.set1 ~= false,
					set2 = group.set2 ~= false,
					includeInFullDPS = group.includeInFullDPS == true,
					isDefault = isDefault,
					isCurse = ge.skillTypes ~= nil and ge.skillTypes[SkillType.AppliesCurse] == true,
					statSets = statSetsOut,
					problem = problem,
					gems = gemListOut,
				})
			end
		end
	end

	-- Cross-skill Ground-Ignite Combo calculation (data-driven)
	local combos = {}
	local hazards = {}
	if #setupCandidates > 0 and #detonatorCandidates > 0 then
		-- Pick the most oil Fire and the detonator that burns hardest with it (not the setup skill itself unless alone)
		table.sort(setupCandidates, function(a, b) return a.unscalableFireAdded > b.unscalableFireAdded end)
		local setup = setupCandidates[1]
		local bestDet = nil
		local function burnWith(d) return (setup.unscalableFireAdded + d.detFireExpected) * d.activeBurnFactor end
		for _, d in ipairs(detonatorCandidates) do
			if d.groupIndex ~= setup.groupIndex then
				if not bestDet or burnWith(d) > burnWith(bestDet) then
					bestDet = d
				end
			end
		end
		if not bestDet then bestDet = detonatorCandidates[1] end

		if setup and bestDet then
			local dotCap = (data and data.misc and data.misc.DotDpsCap) or 35000000
			local totalExp = setup.unscalableFireAdded + bestDet.detFireExpected
			local totalMin = setup.unscalableFireAdded + bestDet.detFireMin
			local totalMax = setup.unscalableFireAdded + bestDet.detFireMax
			local comboExp = math.min(totalExp * bestDet.activeBurnFactor, dotCap)
			local comboMin = math.min(totalMin * bestDet.activeBurnFactor, dotCap)
			local comboMax = math.min(totalMax * bestDet.activeBurnFactor, dotCap)
			local setupShare = (totalExp > 0) and (setup.unscalableFireAdded / totalExp * 100) or 0
			local detShare = (totalExp > 0) and (bestDet.detFireExpected / totalExp * 100) or 0
			table.insert(combos, {
				type = "oil_ground_ignite",
				setupSkill = setup.skillName,
				setupGroupIndex = setup.groupIndex,
				setupWS = setup.ws,
				setupPermyriad = setup.permyriad,
				setupFireAvg = M.roundNum(setup.fireStoredCombinedAvg, 1),
				oilUnscalableFire = M.roundNum(setup.unscalableFireAdded, 1),
				detonatorSkill = bestDet.skillName,
				detonatorGroupIndex = bestDet.groupIndex,
				detonatorWS = bestDet.ws,
				detonatorMergedFireAvg = M.roundNum(bestDet.detFireExpected, 1),
				setupSharePct = M.roundNum(setupShare, 1),
				detonatorSharePct = M.roundNum(detShare, 1),
				activeBurnFactor = M.roundNum(bestDet.activeBurnFactor, 8),
				IgniteMagnitudeEffect = M.roundNum(bestDet.magEffect, 3),
				rateMod = M.roundNum(bestDet.rateMod, 3),
				effMult = M.roundNum(bestDet.effMult, 4),
				ComboIgniteDPS = M.roundNum(comboExp, 1),
				ComboIgniteDPSNoDouble = M.roundNum(comboMin, 1),
				ComboIgniteDPSDoubled = M.roundNum(comboMax, 1),
				-- detonatorMergedFireAvg and every figure of the combo include Emergency Reload; this is without it
				emergencyReloadPct = bestDet.reloadPct,
				ComboIgniteDPSNoReload = M.roundNum(math.min(
					(setup.unscalableFireAdded + bestDet.detFireExpected / (1 + bestDet.reloadPct / 100)) * bestDet.activeBurnFactor, dotCap), 1),
				-- Likewise for the Ignite magnitude that Heat gives
				heatIgnitePct = bestDet.heatPct,
				ComboIgniteDPSNoHeat = M.roundNum(math.min(totalExp * bestDet.activeBurnFactor / (1 + bestDet.heatPct / 100), dotCap), 1),
				-- The game text calls the oil's part "unscalable" and no source says what that excludes: this is the
				-- result if Ignite magnitude does not multiply it (ComboIgniteDPS assumes that it does)
				ComboIgniteDPSOilUnscaled = M.roundNum(math.min(
					bestDet.detFireExpected * bestDet.activeBurnFactor
						+ setup.unscalableFireAdded * bestDet.activeBurnFactor / math.max(bestDet.magEffect * bestDet.effectMod, 1), dotCap), 1),
				EffectiveIgniteDuration = M.roundNum(bestDet.igniteDuration, 2),
				TotalDamagePerIgnite = M.roundNum(comboExp * (bestDet.igniteDuration or 0), 0),
			})

			-- Detect Baby-Ignite hazards on setup skill (e.g. Avatar of Fire, or Ring/Glove/Jewel Fire without Elemental Focus)
			for _, h in ipairs(hitNonDetonatorSets) do
				if h.groupIndex == setup.groupIndex and h.ws == setup.ws and h.fireStored > 1 and h.igniteChance > 0 then
					table.insert(hazards, {
						code = "BABY_IGNITE_HAZARD",
						severity = "HIGH",
						skillName = h.skillName,
						statSetLabel = h.statSetLabel,
						fireHitAvg = M.roundNum(h.fireStored, 1),
						igniteChance = M.roundNum(h.igniteChance, 1),
						babyIgniteDPS = M.roundNum(h.igniteDPS, 1),
						message = string.format(
							"%s (%s) deals %.1f Fire hit dmg with %.0f%% Ignite chance -> risks triggering weak Baby Ignite!",
							h.skillName, h.statSetLabel, h.fireStored, h.igniteChance
						),
					})
				end
			end
		end
	end

	-- FullDPS check across active build when 2+ skills are included (or metric == "FullDPS")
	local fullDpsCount = 0
	for _, s in ipairs(skills) do
		if s.includeInFullDPS and not s.isDefault then fullDpsCount = fullDpsCount + 1 end
	end
	local fullDpsVal = 0
	local requestedMetric = metricRef and metricRef.name or options.metric
	if (not fast and fullDpsCount >= 2 and not metricRef) or requestedMetric == "FullDPS" then
		local okF, fOut = pcall(getCalcs().calcFullDPS, build, "MAIN", {})
		if okF and fOut then
			fullDpsVal = fOut.combinedDPS or 0 -- already includes TotalDotDPS
		end
	end

	-- Choose best representative non-default player skill/statSet
	local bestSkill, bestSS, bestSkillScore = nil, nil, -1
	for _, s in ipairs(skills) do
		if not s.isDefault then
			for _, ss in ipairs(s.statSets or {}) do
				local sc = rowScore(ss)
				if sc > bestSkillScore then
					bestSkillScore = sc
					bestSkill = s
					bestSS = ss
				end
			end
		end
	end

	local primary = { name = "CombinedDPS", value = 0, skillName = bestSkill and bestSkill.skillName or "None" }
	if requestedMetric then
		primary.name = requestedMetric
		if requestedMetric == "ComboIgniteDPS" and combos[1] then
			primary.value = combos[1].ComboIgniteDPS
			primary.skillName = combos[1].setupSkill .. " + " .. combos[1].detonatorSkill
		elseif requestedMetric == "FullDPS" then
			primary.value = M.roundNum(fullDpsVal, 1)
		elseif requestedMetric ~= "ComboIgniteDPS" then
			local bestVal = -1
			for _, s in ipairs(skills) do
				local wanted = not s.isDefault
				if metricRef and metricRef.groupIndex then wanted = (s.groupIndex == metricRef.groupIndex) end
				for _, ss in ipairs(wanted and s.statSets or {}) do
					local isRefSet = not (metricRef and metricRef.statSetIndex) or ss.statSetIndex == metricRef.statSetIndex
					local val = isRefSet and getRowMetric(ss, requestedMetric) or -1
					if val > bestVal then
						bestVal = val
						primary.value = val
						primary.skillName = s.skillName
						primary.groupIndex = s.groupIndex
						primary.statSetIndex = ss.statSetIndex
						primary.weaponSet = s.ws
					end
				end
			end
		end
		if requestedMetric == "ComboIgniteDPS" and combos[1] then
			primary.setupGroupIndex = combos[1].setupGroupIndex
			primary.detonatorGroupIndex = combos[1].detonatorGroupIndex
		end
	else
		if combos[1] and (combos[1].ComboIgniteDPS or 0) > 0 then
			primary.name = "ComboIgniteDPS"
			primary.value = combos[1].ComboIgniteDPS
			primary.skillName = combos[1].setupSkill .. " + " .. combos[1].detonatorSkill
			primary.setupGroupIndex = combos[1].setupGroupIndex
			primary.detonatorGroupIndex = combos[1].detonatorGroupIndex
		elseif fullDpsVal > bestSkillScore and fullDpsCount >= 2 then
			primary.name = "FullDPS"
			primary.value = M.roundNum(fullDpsVal, 1)
			primary.skillName = "FullDPS (" .. fullDpsCount .. " skills)"
		elseif bestSS then
			primary.groupIndex = bestSkill.groupIndex
			primary.statSetIndex = bestSS.statSetIndex
			primary.weaponSet = bestSkill.ws
			local mDps = bestSS.Minion and (bestSS.Minion.CombinedDPS or 0) or 0
			local cDps = bestSS.CombinedDPS or 0
			local tDps = bestSS.TotalDPS or 0
			local dotDps = bestSS.TotalDotDPS or 0
			local ignDps = bestSS.IgniteDPS or 0
			local psnDps = bestSS.PoisonDPS or 0
			local bldDps = bestSS.BleedDPS or 0
			if bestSS.perUse and mDps == 0 and bestSS.EstimatedDPS > 0 then
				primary.name = dotDps > tDps and "TotalDotDPS" or "TotalDPS"
				primary.value = math.max(dotDps, tDps)
			elseif mDps > math.max(cDps, tDps) and mDps > 0 then
				primary.name = "MinionCombinedDPS"
				primary.value = mDps
			elseif ignDps > 0 and ignDps >= math.max(tDps * 0.25, dotDps * 0.5) and (bestSS.WithIgniteDPS or 0) > 0 then
				primary.name = bestSS.isMerging and "MergedWithIgniteDPS" or "WithIgniteDPS"
				primary.value = bestSS[primary.name]
			elseif psnDps > 0 and psnDps >= tDps * 0.25 and (bestSS.WithPoisonDPS or 0) > 0 then
				primary.name = "WithPoisonDPS"
				primary.value = bestSS.WithPoisonDPS
			elseif bldDps > 0 and bldDps >= tDps * 0.25 and (bestSS.WithBleedDPS or 0) > 0 then
				primary.name = "WithBleedDPS"
				primary.value = bestSS.WithBleedDPS
			elseif dotDps > math.max(tDps, cDps) * 0.5 and dotDps >= tDps then
				primary.name = "TotalDotDPS"
				primary.value = dotDps
			elseif bestSS.isMerging and (bestSS.MergedTotalDPS or 0) > 0 then
				primary.name = "MergedTotalDPS"
				primary.value = bestSS.MergedTotalDPS
			elseif cDps > 0 then
				primary.name = "CombinedDPS"
				primary.value = cDps
			else
				primary.name = "TotalDPS"
				primary.value = tDps
			end
			primary.perUse = (bestSS.perUse and mDps == 0 and bestSS.EstimatedDPS == 0) and true or nil -- damage of one use, not per second
		end
		-- The build's real damage may be in a skill PoB cannot calculate. Then the best of the rest is a side effect
		-- worth next to nothing, not the damage of the build: name the skills that are missing instead.
		if (primary.value or 0) < 20 * (build.characterLevel or 1) then
			local missing = {}
			for _, s in ipairs(skills) do
				if s.problem and not s.isDefault then table.insert(missing, s.skillName) end
			end
			if #missing > 0 then primary.missing = missing end
		end
	end

	return {
		engineVersion = M.VERSION,
		character = {
			className = build.spec.curClassName,
			ascendClassName = build.spec.curAscendClassName,
			level = build.characterLevel,
			activeSpec = build.treeTab and build.treeTab.activeSpec or 1,
			allocatedNodes = allocTotal,
			mainNodes = mainCount,
			weaponSet1Nodes = ws1Count,
			weaponSet2Nodes = ws2Count,
		},
		ws1 = ws1,
		ws2 = ws2,
		gemColors = gemColors,
		breaks = breaks,
		dropInSafe = (#breaks == 0 and #hazards == 0),
		skills = skills,
		combos = combos,
		hazards = hazards,
		fullDPS = fullDpsCount >= 2 and M.roundNum(fullDpsVal, 1) or nil,
		primaryMetric = primary,
		bestSkillGroupIndex = bestSkill and bestSkill.groupIndex or build.mainSocketGroup,
		itemWarnings = not fast and M.scanItemWarnings() or nil,
	}
end

-- Create a reusable, PoB2-native GetMiscCalculator fast evaluator (~20ms per call)
-- for sweeps (support gems, passive tree nodes, scalar stat sensitivity).
-- Call :cleanup() unconditionally in an xpcall/finally guard after sweeping!
function M.createFastMetricEvaluator(baseState, opts)
	opts = opts or {}
	local pm = baseState and baseState.primaryMetric or { name = "CombinedDPS", value = 0 }
	local pmName = opts.metric or pm.name or "CombinedDPS"
	local combos = baseState and baseState.combos or {}
	local isCombo = (pmName == "ComboIgniteDPS" and combos[1] ~= nil)

	local restores = {}
	local function buildCalcForTarget(gIdx, ssIdx, ws, suppressNoHit)
		local group = build.skillsTab.socketGroupList[gIdx]
		local ag = M.getGroupPrimaryActiveGem(group)
		local ge = M.getPrimaryGrantedEffect(group, ag)
		local ss = ge and ge.statSets and ge.statSets[ssIdx or 1]

		local origSS = ag and ge and ag.statSet and ag.statSet[ge.id]
		local origSSC = ag and ge and ag.statSetCalcs and ag.statSetCalcs[ge.id]
		local removedPos = nil
		if suppressNoHit and ss and ss.stats then
			local idx = findInArray(ss.stats, "display_statset_no_hit_damage")
			if idx then
				table.remove(ss.stats, idx)
				removedPos = idx
			end
		end
		if ag and ge then
			ag.statSet = ag.statSet or {}
			ag.statSetCalcs = ag.statSetCalcs or {}
			ag.statSet[ge.id] = ssIdx or 1
			ag.statSetCalcs[ge.id] = ssIdx or 1
			build.skillsTab:ProcessSocketGroup(group)
		end
		build.mainSocketGroup = gIdx
		build.calcsTab:BuildOutput()
		local calcFunc, calcBase = getCalcs().getMiscCalculator(build)

		-- Keep statSet & no-hit suppression active for the lifetime of fastEv, and restore in cleanup()!
		table.insert(restores, function()
			if removedPos and ss and ss.stats then
				table.insert(ss.stats, removedPos, "display_statset_no_hit_damage")
			end
			if ag and ge then
				ag.statSet[ge.id] = origSS
				ag.statSetCalcs[ge.id] = origSSC
				build.skillsTab:ProcessSocketGroup(group)
			end
		end)
		return calcFunc, calcBase, ge
	end

	local savedMainGroup = build.mainSocketGroup
	local evalObj = { pmName = pmName, baseValue = pm.value or 0, isCombo = isCombo }

	if isCombo then
		local cb = combos[1]
		local sIdx = cb.setupGroupIndex
		local dIdx = cb.detonatorGroupIndex
		local sWs = cb.setupWS or 1
		local dWs = cb.detonatorWS or 2
		local dSkillRow = nil
		for _, s in ipairs(baseState.skills or {}) do
			if s.groupIndex == dIdx then dSkillRow = s break end
		end
		local dSS = dSkillRow and dSkillRow.statSets and dSkillRow.statSets[1]
		local dIsMerging = dSS and dSS.isMerging == true
		local dDmChance = dWs == 2 and getDoubleMergingChanceForWs(2) or getDoubleMergingChanceForWs(1)
		local sPermyriad = (cb.setupPermyriad or 15000) / 10000

		-- Find setup statSet index carrying oil_ground_ignite
		local sGroup = build.skillsTab.socketGroupList[sIdx]
		local sAg = M.getGroupPrimaryActiveGem(sGroup)
		local sGe = M.getPrimaryGrantedEffect(sGroup, sAg)
		local sSsIdx = 2
		if sGe and sGe.statSets then
			for i, ss in ipairs(sGe.statSets) do
				if getConstantStatValue(ss, "skill_main_hand_total_attack_fire_damage_permyriad_to_add_as_unscalable_damage_to_oil_ground_ignite") then
					sSsIdx = i
					break
				end
			end
		end

		local sCalc, sBase = buildCalcForTarget(sIdx, sSsIdx, sWs, true)
		local dCalc, dBase, dGe = buildCalcForTarget(dIdx, 1, dWs, false)
		-- The calculator only returns the output table: remember which env produced it to read its modifiers
		local calcs = getCalcs()
		local origPerform = calcs.perform
		local lastEnv = nil
		calcs.perform = function(env, ...)
			lastEnv = env
			return origPerform(env, ...)
		end
		table.insert(restores, function() calcs.perform = origPerform end)
		local baseFactor = cb.activeBurnFactor or 1
		local targetScope = opts.scope -- "setup", "detonator", or "both" (default)

		function evalObj.eval(override, fastOpts)
			local sOv = copyTable(override or {}, true)
			sOv.mainSocketGroup = sIdx
			sOv.weaponSet = sWs
			local sOut = (targetScope == "detonator") and sBase or (sCalc(sOv, false, fastOpts) or {})

			local dOv = copyTable(override or {}, true)
			dOv.mainSocketGroup = dIdx
			dOv.weaponSet = dWs
			local dOut = (targetScope == "setup") and dBase or (dCalc(dOv, false, fastOpts) or {})

			local oilFire = (sOut.FireStoredCombinedAvg or 0) * sPermyriad
			local dFire = dOut.FireStoredCombinedAvg or 0
			local dProj = dOut.ProjectileCount or 1
			local dMerged = dIsMerging and (dFire * mergedFragments(dProj, dDmChance)) or dFire

			local factor, reloadPct = baseFactor, cb.emergencyReloadPct or 0
			if targetScope ~= "setup" and lastEnv and lastEnv.player.output == dOut then
				factor = computeBurnFactor(lastEnv, cb.detonatorSkill).active
				reloadPct = emergencyReloadPct(lastEnv, dGe)
			end
			local val = (oilFire + dMerged * (1 + reloadPct / 100)) * factor
			local minEHP = math.min(sOut.TotalEHP or dOut.TotalEHP or 0, dOut.TotalEHP or sOut.TotalEHP or 0)
			return val, minEHP, dOut
		end
	else
		local useFullDPS = (pmName == "FullDPS")
		local tIdx = opts.groupIndex or pm.groupIndex or (baseState and baseState.bestSkillGroupIndex) or 1
		local tGroup = build.skillsTab.socketGroupList[tIdx]
		local tWs = (tGroup and tGroup.set2 ~= false and tGroup.set1 == false) and 2 or 1
		for _, s in ipairs(baseState and baseState.skills or {}) do
			if s.groupIndex == tIdx then tWs = s.ws end -- the set the exact evaluation chose
		end
		local tSsIdx = opts.statSetIndex or (tIdx == pm.groupIndex and pm.statSetIndex) or 1
		if useFullDPS then
			-- Full DPS counts each skill with the statSet selected in the build, so keep that selection
			local tAg = M.getGroupPrimaryActiveGem(tGroup)
			local tG = M.getPrimaryGrantedEffect(tGroup, tAg)
			tSsIdx = tAg and tG and tAg.statSet and tonumber(tAg.statSet[tG.id]) or 1
		end
		local tCalc, tBase, tGe = buildCalcForTarget(tIdx, tSsIdx, tWs, false)
		local isMerging = tGe and tGe.skillTypes and tGe.skillTypes[SkillType.Merging] == true
		local dmChance = isMerging and getDoubleMergingChanceForWs(tWs) or 0

		function evalObj.eval(override, fastOpts)
			local ov = copyTable(override or {}, true)
			ov.mainSocketGroup = tIdx
			ov.weaponSet = tWs
			local out = tCalc(ov, useFullDPS, fastOpts) or {}
			local val = 0
			if pmName == "FullDPS" then
				val = out.FullDPS or 0 -- already includes FullDotDPS
			elseif pmName == "MinionCombinedDPS" and out.Minion then
				val = (out.Minion.CombinedDPS or out.Minion.TotalDPS or 0) * getMinionCount(out, tGe, M.getGroupPrimaryActiveGem(tGroup))
			elseif pmName == "MergedWithIgniteDPS" and isMerging then
				val = mergedWithIgnite(out, mergedFragments(out.ProjectileCount or 1, dmChance))
			elseif pmName == "MergedTotalDPS" and isMerging then
				val = (out.TotalDPS or 0) * mergedFragments(out.ProjectileCount or 1, dmChance)
			else
				val = out[pmName] or out.CombinedDPS or out.TotalDPS or 0
			end
			return val, (out.TotalEHP or 0), out
		end
	end

	function evalObj.cleanup()
		for i = #restores, 1, -1 do
			pcall(restores[i])
		end
		build.mainSocketGroup = savedMainGroup
		build.calcsTab:BuildOutput()
	end

	return evalObj
end

return M
