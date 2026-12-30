-- Headless Path of Building (PoE2 1.0.1) Universal Live Trade Candidate Simulator
-- Backed by pob_core.lua — simulates real Item replacement, preserves Runes/Anoint/Catalyst,
-- evaluates unified primaryMetric (including Oil Ground combo, Hits, DoTs, Minions), dual WS breaks & hazards.
-- Run from vendor/PathOfBuilding-PoE2/src via:
--   LUA_PATH="../../../shims/?.lua;../runtime/lua/?.lua;../runtime/lua/?/init.lua;./?.lua" \
--   luajit ../../../pob_eval_items.lua <xml_path> <candidates_json> <eval_out_json> [options_json]

local xmlPath = arg and arg[1]
local candPath = arg and arg[2]
local outJsonPath = arg and arg[3]
local optionsPath = arg and arg[4]

if not xmlPath or not candPath or not outJsonPath then
	io.stderr:write("Usage: luajit pob_eval_items.lua <xml_path> <candidates_json> <eval_out_json> [options_json]\n")
	os.exit(1)
end

local scriptDir = (arg and arg[0] and arg[0]:match("^(.*)[/\\][^/\\]+$")) or "../../.."
local dkjson = require("dkjson")
-- PoB2 calcs make LuaJIT abort traces endlessly; the plain interpreter is ~4-5x faster with identical results.
if jit then jit.off() end
dofile("HeadlessWrapper.lua")
local core = dofile(scriptDir .. "/pob_core.lua")

local options = {}
if optionsPath then
	local ok, rawOpts = pcall(core.readFile, optionsPath)
	if ok and rawOpts and #rawOpts > 0 then
		options = dkjson.decode(rawOpts) or {}
	end
end

local xmlText = core.readFile(xmlPath)
core.initBuild(xmlText, options)
core.applyProfile(options)
local baseState = core.evaluateBuildState(options)

local basePM = (baseState.primaryMetric and baseState.primaryMetric.value) or 0
local baseEhpMin = math.min((baseState.ws1 and baseState.ws1.TotalEHP) or 1, (baseState.ws2 and baseState.ws2.TotalEHP) or 1)
local tGroup = build.skillsTab.socketGroupList[baseState.bestSkillGroupIndex or 1]
local baseWs = (tGroup and tGroup.set1 ~= false and tGroup.set2 == false) and baseState.ws1 or (baseState.ws2 or baseState.ws1)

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

local baseSkillHit = 0
local function extractSkillDpsForGroup(st, gIdx)
	for _, s in ipairs(st.skills or {}) do
		if s.groupIndex == gIdx and s.statSets then
			local ss = s.statSets[2] or s.statSets[1]
			if ss then return ss.WithIgniteDPS or ss.MergedTotalDPS or ss.TotalDPS or 0 end
		end
	end
	return 0
end
baseSkillHit = extractSkillDpsForGroup(baseState, baseState.bestSkillGroupIndex)

local candidates = dkjson.decode(core.readFile(candPath)) or {}
local results = {}

for _, entry in ipairs(candidates) do
	local slotName = entry.slotName
	local rawText = entry.rawText or ""
	local slot = core.resolveSlot(slotName)
	local evalRow = {
		id = entry.id,
		slotName = slotName,
		parsedOk = false,
		copiedAnoint = false,
		copiedRunes = false,
		parseError = nil,
	}

	if not slot then
		evalRow.parseError = "Unknown slot: " .. tostring(slotName)
	else
		local origId = slot.selItemId
		local mutLog = core.applyMutations({
			replaceItems = {
				{
					slotName = slotName,
					rawText = rawText,
					preserveRunes = true,
					preserveAnoint = true,
					preserveCatalyst = false,
				},
			},
		})
		local newItem = slot.selItemId > 0 and build.itemsTab.items[slot.selItemId] or nil
		evalRow.warnings = mutLog.warnings
		if #mutLog.errors > 0 or not newItem or not newItem.base then
			evalRow.parseError = table.concat(mutLog.errors, "; ")
			if evalRow.parseError == "" then evalRow.parseError = "Item parse failed" end
		else
			local isWeaponSlot = slotName:match("^Weapon") ~= nil
			local weaponDps = (newItem.weaponData and newItem.weaponData[1] and newItem.weaponData[1].TotalDPS) or 0
			if isWeaponSlot and weaponDps <= 0 then
				evalRow.parseError = "Weapon parsed with 0 DPS"
			else
				local okSim, st = pcall(core.evaluateBuildState, {
					baseState = baseState,
					fast = true,
					skillGroupIndices = evalGroups,
					metricRef = baseState.primaryMetric,
				})
				if okSim and st then
					local pmVal = (st.primaryMetric and st.primaryMetric.value) or 0
					local dPM = core.roundNum(core.pctDelta(pmVal, basePM), 2)
					local w = (tGroup and tGroup.set1 ~= false and tGroup.set2 == false) and st.ws1 or (st.ws2 or st.ws1)
					local nEhpMin = math.min((st.ws1 and st.ws1.TotalEHP) or 1, (st.ws2 and st.ws2.TotalEHP) or 1)
					local dEHP = core.roundNum(core.pctDelta(nEhpMin, baseEhpMin), 2)

					evalRow.parsedOk = true
					evalRow.cannotFireAmmo = (newItem.baseName == "Trarthan Cannon") or (rawText:find("Cannot load or fire Ammunition", 1, true) ~= nil)
					evalRow.weaponDPS = isWeaponSlot and core.roundNum(weaponDps, 1) or nil
					evalRow.primaryMetricName = st.primaryMetric and st.primaryMetric.name
					evalRow.primaryMetricValue = pmVal
					evalRow.dPrimaryMetric = dPM
					evalRow.WithIgniteDPS = pmVal
					evalRow.IgniteDPS = st.combos and st.combos[1] and st.combos[1].ComboIgniteDPS or pmVal
					evalRow.TotalDPS = core.roundNum(extractSkillDpsForGroup(st, baseState.bestSkillGroupIndex), 1)
					evalRow.TotalEHP = core.roundNum(nEhpMin, 1)
					evalRow.dWithIgniteDPS = dPM
					evalRow.dIgniteDPS = dPM
					evalRow.dTotalDPS = core.roundNum(core.pctDelta(evalRow.TotalDPS, baseSkillHit), 2)
					evalRow.dTotalEHP = dEHP
					evalRow.dPhysMaxHit = core.roundNum(core.pctDelta(w.PhysicalMaximumHitTaken, baseWs.PhysicalMaximumHitTaken), 2)
					evalRow.dFireMaxHit = core.roundNum(core.pctDelta(w.FireMaximumHitTaken, baseWs.FireMaximumHitTaken), 2)
					evalRow.dColdMaxHit = core.roundNum(core.pctDelta(w.ColdMaximumHitTaken, baseWs.ColdMaximumHitTaken), 2)
					evalRow.dLightMaxHit = core.roundNum(core.pctDelta(w.LightningMaximumHitTaken, baseWs.LightningMaximumHitTaken), 2)
					evalRow.dChaosMaxHit = core.roundNum(core.pctDelta(w.ChaosMaximumHitTaken, baseWs.ChaosMaximumHitTaken), 2)
					evalRow.dArmour = core.roundNum(core.pctDelta(w.Armour, baseWs.Armour), 2)
					evalRow.dLife = core.roundNum(core.pctDelta(w.Life, baseWs.Life), 2)
					evalRow.breaks = st.breaks or {}
					evalRow.hazards = st.hazards or {}
					evalRow.dropInSafe = (#(evalRow.breaks) == 0 and #(evalRow.hazards) == 0)
					evalRow.FireResist = w.FireResist
					evalRow.ColdResist = w.ColdResist
					evalRow.LightningResist = w.LightningResist
					evalRow.ChaosResist = w.ChaosResist
					evalRow.FireOvercap = w.FireResistOverCap
					evalRow.ColdOvercap = w.ColdResistOverCap
					evalRow.LightOvercap = w.LightningResistOverCap
					evalRow.minEleOvercap = w.minEleOvercap
					evalRow.Armour = w.Armour
					evalRow.Life = w.Life
					evalRow.PhysMaxHit = w.PhysicalMaximumHitTaken
					evalRow.FireMaxHit = w.FireMaximumHitTaken
					evalRow.ChaosMaxHit = w.ChaosMaximumHitTaken
					evalRow.runeSockets = #(newItem.sockets or {})
					evalRow.Str = w.Str
					evalRow.Dex = w.Dex
					evalRow.Int = w.Int
					evalRow.SpiritUnreserved = w.SpiritUnreserved

					if baseState.primaryMetric and baseState.primaryMetric.detonatorGroupIndex then
						local dDps = extractSkillDpsForGroup(st, baseState.primaryMetric.detonatorGroupIndex)
						local bDet = extractSkillDpsForGroup(baseState, baseState.primaryMetric.detonatorGroupIndex)
						evalRow.dIncendiaryWithIgniteDPS = core.roundNum(core.pctDelta(dDps, bDet), 2)
						evalRow.dIncendiaryIgniteDPS = evalRow.dIncendiaryWithIgniteDPS
					end
				else
					evalRow.parseError = tostring(st)
				end
			end
		end

		-- Cleanly restore original slot item for next candidate
		slot:SetSelItemId(origId or 0)
		build.itemsTab:PopulateSlots()
		build.itemsTab:UpdateSockets()
	end

	table.insert(results, evalRow)
end

core.writeFile(outJsonPath, dkjson.encode(results, { indent = true }))
print(string.format("Evaluated %d trade candidates -> %s", #results, outJsonPath))
