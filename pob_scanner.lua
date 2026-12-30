-- Headless Path of Building (PoE2 1.0.1) Universal Build Analyzer & Upgrade Scanner
-- Backed by pob_core.lua — zero hardcoded build names, dual weapon-set aware, multi-statSet & combo aware.
-- Run from vendor/PathOfBuilding-PoE2/src via:
--   LUA_PATH="../../../shims/?.lua;../runtime/lua/?.lua;../runtime/lua/?/init.lua;./?.lua" \
--   luajit ../../../pob_scanner.lua <xml_path> <out_json_path> [options_json_path]

local xmlPath = arg and arg[1]
local outJsonPath = arg and arg[2]
local optionsPath = arg and arg[3]

if not xmlPath or not outJsonPath then
	io.stderr:write("Usage: luajit pob_scanner.lua <xml_path> <out_json_path> [options_json_path]\n")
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
local initMeta = core.initBuild(xmlText, options)
local profMeta = core.applyProfile(options)
local baseState = core.evaluateBuildState(options)

local result = {
	engineVersion = core.VERSION,
	errors = {},
	initMeta = initMeta,
	profMeta = profMeta,
	primaryMetric = baseState.primaryMetric,
	character = {},
	ws1 = baseState.ws1,
	ws2 = baseState.ws2,
	gemColors = baseState.gemColors,
	breaks = baseState.breaks,
	combos = baseState.combos,
	hazards = baseState.hazards,
	skillsAudit = {},
	targetSkill = {},
	combatScenario = nil,
	itemWarnings = baseState.itemWarnings or {},
	statSensitivity = {},
	slotContributions = {},
	passiveTree = {},
	gems = {},
	tradeQueries = {},
}

-- options.sections (list of stage names) limits the scan, e.g. a trade search does not need the tree optimizer
local wantedStages = nil
if type(options.sections) == "table" and #options.sections > 0 then
	wantedStages = {}
	for _, name in ipairs(options.sections) do wantedStages[name] = true end
end

local function safeRun(name, fn)
	if wantedStages and not wantedStages[name] then return end
	if options.skipTrade and name == "generateTradeQueries" then return end
	local ok, err = xpcall(fn, debug.traceback)
	if not ok then
		io.stderr:write("[WARN] " .. name .. " failed: " .. tostring(err) .. "\n")
		table.insert(result.errors, { stage = name, error = tostring(err) })
	end
end

local baseMetricVal = baseState.primaryMetric and baseState.primaryMetric.value or 0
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

local function getRepresentativeWsSnap(st)
	local tGroup = build.skillsTab.socketGroupList[st.bestSkillGroupIndex or 1]
	if tGroup and tGroup.set1 ~= false and tGroup.set2 == false then
		return st.ws1
	end
	return st.ws2 or st.ws1
end

local baseRepWs = getRepresentativeWsSnap(baseState)
local baseMinEHP = math.min((baseState.ws1 and baseState.ws1.TotalEHP) or 1, (baseState.ws2 and baseState.ws2.TotalEHP) or 1)

-- 1. Populate character, skillsAudit, targetSkill from universal evaluateBuildState
safeRun("populateBaseline", function()
	local ch = baseState.character or {}
	local w = baseRepWs or {}
	result.character = {
		className = ch.className,
		ascendClassName = ch.ascendClassName,
		level = ch.level,
		activeSpec = ch.activeSpec,
		allocatedNodes = ch.allocatedNodes,
		mainNodes = ch.mainNodes,
		weaponSet1Nodes = ch.weaponSet1Nodes,
		weaponSet2Nodes = ch.weaponSet2Nodes,
		Str = w.Str, ReqStr = w.ReqStr, StrSlack = w.StrSlack,
		Dex = w.Dex, ReqDex = w.ReqDex, DexSlack = w.DexSlack,
		Int = w.Int, ReqInt = w.ReqInt, IntSlack = w.IntSlack,
		Life = w.Life,
		Mana = w.Mana,
		EnergyShield = w.EnergyShield,
		Armour = w.Armour,
		Evasion = w.Evasion,
		PhysicalDamageReduction = w.PhysicalDamageReduction,
		Spirit = w.Spirit,
		SpiritUnreserved = w.SpiritUnreserved,
		FireResist = w.FireResist, FireResistOverCap = w.FireResistOverCap,
		ColdResist = w.ColdResist, ColdResistOverCap = w.ColdResistOverCap,
		LightningResist = w.LightningResist, LightningResistOverCap = w.LightningResistOverCap,
		ChaosResist = w.ChaosResist, ChaosResistOverCap = w.ChaosResistOverCap,
		LifeRegenRecovery = w.LifeRegenRecovery,
		TotalEHP = w.TotalEHP,
		PhysicalMaximumHitTaken = w.PhysicalMaximumHitTaken,
		FireMaximumHitTaken = w.FireMaximumHitTaken,
		ColdMaximumHitTaken = w.ColdMaximumHitTaken,
		LightningMaximumHitTaken = w.LightningMaximumHitTaken,
		ChaosMaximumHitTaken = w.ChaosMaximumHitTaken,
		EffectiveMovementSpeedMod = w.EffectiveMovementSpeedMod,
		MaximumRage = w.MaximumRage,
	}

	for _, s in ipairs(baseState.skills or {}) do
		local bestSS = s.statSets and (s.statSets[2] or s.statSets[1]) or {}
		local bestIgn = 0
		for _, ss in ipairs(s.statSets or {}) do
			if (ss.IgniteDPS or 0) > bestIgn then bestIgn = ss.IgniteDPS end
		end
		table.insert(result.skillsAudit, {
			groupIndex = s.groupIndex,
			skillName = s.skillName,
			effectiveLevel = s.effectiveLevel,
			quality = s.quality,
			weaponSetLabel = s.weaponSetLabel,
			set1 = s.set1,
			set2 = s.set2,
			TotalDPS = bestSS.MergedTotalDPS or bestSS.TotalDPS or 0,
			IgniteDPS = bestIgn > 0 and bestIgn or (bestSS.IgniteDPS or 0),
			TotalDotDPS = bestSS.TotalDotDPS or 0,
			WithIgniteDPS = bestSS.WithIgniteDPS or 0,
			CombinedDPS = bestSS.CombinedDPS or 0,
			AverageDamage = bestSS.AverageHit or bestSS.AverageDamage or 0,
			Speed = bestSS.Speed or 0,
			Cooldown = bestSS.Cooldown or 0,
			HitChance = bestSS.HitChance or 0,
			CritChance = bestSS.CritChance or 0,
			ManaCost = bestSS.ManaCost or 0,
			statSets = s.statSets,
			gems = s.gems,
		})
	end

	local tSkill = nil
	for _, s in ipairs(baseState.skills or {}) do
		if s.groupIndex == baseState.bestSkillGroupIndex then tSkill = s break end
	end
	local tSS = tSkill and tSkill.statSets and (tSkill.statSets[2] or tSkill.statSets[1]) or {}
	local tCombo = baseState.combos and baseState.combos[1] or nil
	result.targetSkill = {
		groupIndex = baseState.bestSkillGroupIndex,
		primaryDpsStat = baseState.primaryMetric and baseState.primaryMetric.name or "CombinedDPS",
		primaryMetricValue = baseMetricVal,
		skillName = (baseState.primaryMetric and baseState.primaryMetric.skillName) or (tSkill and tSkill.skillName) or "Unknown",
		weaponSetLabel = tSkill and tSkill.weaponSetLabel or "?",
		TotalDPS = tSS.MergedTotalDPS or tSS.TotalDPS or 0,
		IgniteDPS = tCombo and tCombo.ComboIgniteDPS or tSS.IgniteDPS or 0,
		WithIgniteDPS = tCombo and tCombo.ComboIgniteDPS or tSS.WithIgniteDPS or 0,
		CombinedDPS = tSS.CombinedDPS or 0,
		AverageDamage = tSS.AverageDamage or 0,
		Speed = tSS.Speed or 0,
		HitChance = tSS.HitChance or 0,
		CritChance = tSS.CritChance or 0,
		ManaCost = tSS.ManaCost or 0,
	}
	if tCombo then
		result.combatScenario = {
			TotalDPS = tSS.MergedTotalDPS or tSS.TotalDPS or 0,
			IgniteDPS = tCombo.ComboIgniteDPS,
			WithIgniteDPS = tCombo.ComboIgniteDPS,
			CombinedDPS = tCombo.ComboIgniteDPS,
		}
	end
end)

-- 2. Stat Sensitivity Scanner (hypothetical scalar probe mods via fast evaluator)
safeRun("scanStatSensitivity", function()
	local pmName = baseState.primaryMetric and baseState.primaryMetric.name or "CombinedDPS"
	local testMods = {
		"Adds 30 to 50 Fire Damage to Attacks",
		"Adds 30 to 50 Physical Damage to Attacks",
		"Adds 30 to 50 Lightning Damage to Attacks",
		"25% increased Fire Damage",
		"25% increased Elemental Damage with Attacks",
		"25% increased Spell Damage",
		"25% increased Chaos Damage",
		"25% increased Projectile Damage",
		"20% increased Critical Strike Chance",
		"20% increased Ignite Magnitude",
		"20% increased Magnitude of Damaging Ailments you inflict",
		"Ignites you inflict deal Damage 15% faster",
		"+1 to Level of all Projectile Skills",
		"+1 to Level of all Spell Skills",
		"+1 to Level of all Minion Skills",
		"15% increased Attack Speed",
		"15% increased Cast Speed",
		"Minions deal 25% increased Damage",
		"Enemies in your Presence have -10% to Fire Resistance",
		"+100 to maximum Life",
		"+150 to maximum Energy Shield",
		"+500 to Armour",
		"+500 to Evasion Rating",
		"+15% to Chaos Resistance",
	}

	local cfgSet = build.configTab.configSets[build.configTab.activeConfigSetId]
	cfgSet.customModsList = cfgSet.customModsList or {}
	local testBlock = { title = "AdvisorSensTest", enabled = true, text = "" }
	table.insert(cfgSet.customModsList, testBlock)

	for _, modLine in ipairs(testMods) do
		testBlock.text = modLine
		build.configTab:BuildModList()
		build.calcsTab:BuildOutput()
		local st = core.evaluateBuildState({
			fast = true,
			skillGroupIndices = evalGroups,
			metricRef = baseState.primaryMetric,
		})
		local w = getRepresentativeWsSnap(st)
		local newEhpMin = math.min((st.ws1 and st.ws1.TotalEHP) or 1, (st.ws2 and st.ws2.TotalEHP) or 1)
		local dPM = core.roundNum(core.pctDelta(st.primaryMetric.value, baseMetricVal), 2)
		local dEHP = core.roundNum(core.pctDelta(newEhpMin, baseMinEHP), 2)
		table.insert(result.statSensitivity, {
			mod = modLine,
			dPrimaryMetric = dPM,
			dWithIgniteDPS = dPM,
			dIgniteDPS = dPM,
			dCombinedDPS = dPM,
			dTotalEHP = dEHP,
			dPhysMaxHit = core.roundNum(core.pctDelta(w.PhysicalMaximumHitTaken, baseRepWs.PhysicalMaximumHitTaken), 2),
			dFireMaxHit = core.roundNum(core.pctDelta(w.FireMaximumHitTaken, baseRepWs.FireMaximumHitTaken), 2),
			dChaosMaxHit = core.roundNum(core.pctDelta(w.ChaosMaximumHitTaken, baseRepWs.ChaosMaximumHitTaken), 2),
		})
	end

	table.remove(cfgSet.customModsList, #cfgSet.customModsList)
	build.configTab:BuildModList()
	build.calcsTab:BuildOutput()

	table.sort(result.statSensitivity, function(a, b)
		if (a.dPrimaryMetric or 0) ~= (b.dPrimaryMetric or 0) then
			return (a.dPrimaryMetric or 0) > (b.dPrimaryMetric or 0)
		end
		return (a.dTotalEHP or 0) > (b.dTotalEHP or 0)
	end)
end)

-- 3. Slot Bottleneck & Per-Mod Dead-Mod Scanner (real Item replacement via fast evaluator)
local function cloneItemWithoutExplicit(item, skipIdx)
	local cloned = new("Item"):Item(item.raw)
	if not cloned or not cloned.explicitModLines or not cloned.explicitModLines[skipIdx] then
		return nil
	end
	table.remove(cloned.explicitModLines, skipIdx)
	cloned.crafted = false
	cloned.prefixes = {}
	cloned.suffixes = {}
	cloned:BuildAndParseRaw()
	return cloned
end

safeRun("scanSlotContributions", function()
	local pmName = baseState.primaryMetric and baseState.primaryMetric.name or "CombinedDPS"
	local equipped = core.collectEquippedSlots()
	local fastOpts = { nodeAlloc = true, requirementsItems = false, requirementsGems = true, skipEHP = false }
	local fastEv = core.createFastMetricEvaluator(baseState, { metric = pmName })
	local baseFastVal, baseFastEHP = fastEv.eval({}, fastOpts)
	if (baseFastVal or 0) <= 0 then baseFastVal = baseMetricVal end
	if (baseFastEHP or 0) <= 0 then baseFastEHP = baseMinEHP end

	local function checkFastBreaks(out)
		local br = {}
		if (out.Str or 0) < (out.ReqStr or 0) then table.insert(br, string.format("Str %d/%d", math.floor(out.Str or 0), math.floor(out.ReqStr or 0))) end
		if (out.Dex or 0) < (out.ReqDex or 0) then table.insert(br, string.format("Dex %d/%d", math.floor(out.Dex or 0), math.floor(out.ReqDex or 0))) end
		if (out.Int or 0) < (out.ReqInt or 0) then table.insert(br, string.format("Int %d/%d", math.floor(out.Int or 0), math.floor(out.ReqInt or 0))) end
		if (baseRepWs.FireResist or 0) >= 75 and (out.FireResist or 0) < 75 then table.insert(br, string.format("FireRes %d%%", math.floor(out.FireResist or 0))) end
		if (baseRepWs.ColdResist or 0) >= 75 and (out.ColdResist or 0) < 75 then table.insert(br, string.format("ColdRes %d%%", math.floor(out.ColdResist or 0))) end
		if (baseRepWs.LightningResist or 0) >= 75 and (out.LightningResist or 0) < 75 then table.insert(br, string.format("LightRes %d%%", math.floor(out.LightningResist or 0))) end
		return br
	end

	for _, entry in ipairs(equipped) do
		local slot = entry.slot
		local item = entry.item
		local blank = nil
		if slot.slotName:match("^Weapon") then
			blank = new("Item"):Item("Rarity: NORMAL\n" .. item.baseName)
		end

		local okR, remVal, remEhp, remOut = pcall(fastEv.eval, { repSlotName = slot.slotName, repItem = blank }, fastOpts)
		local dDPS = okR and remVal and core.pctDelta(remVal, baseFastVal) or 0
		local dEHP = okR and remEhp and core.pctDelta(remEhp, baseFastEHP) or 0
		local breaks = (okR and remOut) and checkFastBreaks(remOut) or {}

		local modBreakdown, deadMods = {}, {}
		if not options.skipModBreakdown and item.rarity == "RARE" and item.explicitModLines and #item.explicitModLines > 0 then
			for k, ml in ipairs(item.explicitModLines) do
				local modText = core.stripColors(ml.line or "")
				local okClone, modRemoved = pcall(cloneItemWithoutExplicit, item, k)
				if okClone and modRemoved then
					local okM, mVal, mEhp, mOut = pcall(fastEv.eval, { repSlotName = slot.slotName, repItem = modRemoved }, fastOpts)
					if okM and mVal then
						local mdDPS = core.roundNum(core.pctDelta(mVal, baseFastVal), 2)
						local mdEHP = core.roundNum(core.pctDelta(mEhp, baseFastEHP), 2)
						local mBreaks = mOut and checkFastBreaks(mOut) or {}
						local mRow = {
							line = modText,
							dPrimaryMetric = mdDPS,
							dWithIgniteDPS = mdDPS,
							dIgniteDPS = mdDPS,
							dTotalEHP = mdEHP,
							breaks = mBreaks,
						}
						table.insert(modBreakdown, mRow)
						if math.abs(mdDPS) < 0.2 and math.abs(mdEHP) < 0.2 and #(mRow.breaks) == 0 then
							table.insert(deadMods, mRow)
						end
					end
				end
			end
		end

		local modLines = {}
		for _, listName in ipairs({ "implicitModLines", "explicitModLines" }) do
			for _, ml in ipairs(item[listName] or {}) do table.insert(modLines, (core.stripColors(ml.line or ""))) end
		end
		local lost = nil
		if okR and remOut then
			lost = {}
			for key, res in pairs({ fire = "FireResist", cold = "ColdResist", lightning = "LightningResist" }) do
				if (baseRepWs[res] or 0) >= 75 and (remOut[res] or 0) < 75 then lost[key] = 75 - remOut[res] end
			end
			for key, attr in pairs({ strength = "Str", dexterity = "Dex", intelligence = "Int" }) do
				local short = (remOut["Req" .. attr] or 0) - (remOut[attr] or 0)
				if short > 0 and (baseRepWs[attr] or 0) >= (baseRepWs["Req" .. attr] or 0) then lost[key] = short end
			end
			for key, value in pairs(lost) do lost[key] = math.ceil(value) end
		end

		table.insert(result.slotContributions, {
			modLines = modLines,
			mustReplace = lost,
			slotName = slot.slotName,
			nodeId = entry.nodeId,
			itemName = item.name or item.baseName,
			baseName = item.baseName,
			rarity = item.rarity,
			dPrimaryMetric = core.roundNum(dDPS, 2),
			dWithIgniteDPS = core.roundNum(dDPS, 2),
			dIgniteDPS = core.roundNum(dDPS, 2),
			dTotalEHP = core.roundNum(dEHP, 2),
			breaks = breaks,
			modBreakdown = modBreakdown,
			deadMods = deadMods,
		})
	end
	fastEv.cleanup()
end)

-- 4. Passive Tree Optimizer (allocMode-aware Main/WS1/WS2 & From Nothing radius aware via fast evaluator)
safeRun("scanPassiveTree", function()
	local pmName = baseState.primaryMetric and baseState.primaryMetric.name or "CombinedDPS"
	build.spec:BuildAllDependsAndPaths()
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

	local maxDist = 5
	local function computePathsForMode(allocMode)
		local paths, dists, q, qStart, qLen = {}, {}, {}, 1, 0
		for _, n in pairs(build.spec.allocNodes or {}) do
			local nm = n.allocMode or 0
			if nm == 0 or (allocMode > 0 and nm == allocMode) then
				dists[n.id], paths[n.id] = 0, {}
				qLen = qLen + 1
				q[qLen] = n
			end
		end
		for id, n in pairs(build.spec.nodes or {}) do
			if not n.alloc and not isExcludedNode(n) and #(n.intuitiveLeapLikesAffecting or {}) > 0 then
				local forcedGlobal = (n.type == "Keystone" or n.type == "Socket" or n.containJewelSocket)
				if not forcedGlobal or allocMode == 0 then dists[id], paths[id] = 1, { n } end
			end
		end
		while qStart <= qLen do
			local cur = q[qStart]; qStart = qStart + 1
			local cDist = dists[cur.id]
			if cDist < maxDist then
				local curPath = paths[cur.id]
				local okCur = true
				if cur.unlockConstraint then
					for _, reqId in ipairs(cur.unlockConstraint.nodes or {}) do
						if not (build.spec.nodes[reqId] and build.spec.nodes[reqId].alloc) then okCur = false break end
					end
				end
				if okCur then
					for _, other in ipairs(cur.linked or {}) do
						if not other.alloc and not isExcludedNode(other) and not (other.isOnlyWeaponSet and allocMode == 0) then
							local isGlobalBlock = allocMode > 0 and (other.type == "Keystone" or other.type == "Socket" or other.containJewelSocket)
							if not isGlobalBlock then
								local nDist = cDist + 1
								if nDist <= maxDist and (not dists[other.id] or nDist < dists[other.id]) then
									local np = {}
									for i = 1, #curPath do np[i] = curPath[i] end
									np[#np + 1] = other
									dists[other.id], paths[other.id] = nDist, np
									qLen = qLen + 1; q[qLen] = other
								end
							end
						end
					end
				end
			end
		end
		return paths
	end

	local fastTreeDpsOpts = { nodeAlloc = false, requirementsItems = true, requirementsGems = true, skipEHP = true }
	local fastTreeEhpOpts = { nodeAlloc = false, requirementsItems = true, requirementsGems = true, skipEHP = false }
	local fastEv = core.createFastMetricEvaluator(baseState, { metric = pmName })
	local baseFastVal, baseFastEHP = fastEv.eval({}, fastTreeEhpOpts)
	if (baseFastVal or 0) <= 0 then baseFastVal = baseMetricVal end
	if (baseFastEHP or 0) <= 0 then baseFastEHP = baseMinEHP end

	local function isDefStats(s)
		local l = (s or ""):lower()
		return l:find("life") or l:find("energy shield") or l:find("armour") or l:find("evasion") or l:find("resist") or l:find("block") or l:find("defences")
	end

	local unallocated, seenPathSig = {}, {}
	for _, allocMode in ipairs({ 0, 1, 2 }) do
		for id, pathNodes in pairs(computePathsForMode(allocMode)) do
			local node = build.spec.nodes[id]
			if node and #pathNodes >= 1 and (node.type == "Notable" or node.type == "Keystone" or #pathNodes == 1) then
				local ids = {}
				for _, pn in ipairs(pathNodes) do table.insert(ids, pn.id) end
				local pKey = tostring(id) .. ":" .. table.concat(ids, ",")
				if not (allocMode > 0 and seenPathSig[pKey]) then
					seenPathSig[pKey] = true
					local addSet, savedModes, pts = {}, {}, #ids
					for _, pn in ipairs(pathNodes) do
						savedModes[pn] = pn.allocMode
						pn.allocMode = (pn.type == "Keystone" or pn.type == "Socket" or pn.containJewelSocket) and 0 or allocMode
						addSet[pn] = true
					end
					local statsStr = table.concat(node.sd or {}, "; ")
					local callOpts = (allocMode == 0 and isDefStats(statsStr)) and fastTreeEhpOpts or fastTreeDpsOpts
					local okS, fVal, fEhp = pcall(fastEv.eval, { addNodes = addSet }, callOpts)
					for pn, om in pairs(savedModes) do pn.allocMode = om end
					if okS and fVal then
						local dDPS = core.pctDelta(fVal, baseFastVal)
						local dEHP = callOpts.skipEHP and 0 or core.pctDelta(fEhp, baseFastEHP)
						local modeTag = (allocMode == 0) and "Main" or ("WS" .. tostring(allocMode))
						table.insert(unallocated, {
							nodeId = id,
							name = (node.dn or tostring(id)) .. " [" .. modeTag .. "]",
							rawName = node.dn or tostring(id),
							allocMode = allocMode,
							type = node.type,
							stats = statsStr,
							points = pts,
							dPrimaryMetric = core.roundNum(dDPS, 2),
							dWithIgniteDPS = core.roundNum(dDPS, 2),
							dIgniteDPS = core.roundNum(dDPS, 2),
							dTotalEHP = core.roundNum(dEHP, 2),
							dpsPerPoint = core.roundNum(dDPS / pts, 2),
							ehpPerPoint = core.roundNum(dEHP / pts, 2),
						})
					end
				end
			end
		end
	end
	table.sort(unallocated, function(a, b)
		if a.dpsPerPoint ~= b.dpsPerPoint then return a.dpsPerPoint > b.dpsPerPoint end
		return a.ehpPerPoint > b.ehpPerPoint
	end)
	local bestUnalloc = {}
	for i = 1, math.min(15, #unallocated) do table.insert(bestUnalloc, unallocated[i]) end
	local bestEHP = {}
	local ehpSorted = {}
	for _, v in ipairs(unallocated) do table.insert(ehpSorted, v) end
	table.sort(ehpSorted, function(a, b) return a.ehpPerPoint > b.ehpPerPoint end)
	for i = 1, math.min(8, #ehpSorted) do table.insert(bestEHP, ehpSorted[i]) end

	local isTreeValidWithout = core.createTreeValidator()

	local weakest, seenSigs = {}, {}
	for id, node in pairs(build.spec.allocNodes or {}) do
		if node.alloc and not isExcludedNode(node) and not core.isFreeNode(node) and not occupiedSockets[id] and node.depends and #node.depends >= 1 and #node.depends <= 4 then
			local skip, ids, remSet = false, {}, {}
			for _, dep in ipairs(node.depends) do
				if dep ~= node and (isExcludedNode(dep) or occupiedSockets[dep.id]) then skip = true break end
				if dep.type == "ClassStart" or dep.ascendancyName or occupiedSockets[dep.id] then skip = true break end
				table.insert(ids, dep.id)
				remSet[dep] = true
			end
			if not skip then
				table.sort(ids)
				local sig = table.concat(ids, ",")
				if not seenSigs[sig] then
					seenSigs[sig] = true
					if isTreeValidWithout(remSet) then
						local okS, fVal, fEhp, rOut = pcall(fastEv.eval, { removeNodes = remSet }, fastTreeEhpOpts)
						if okS and fVal then
							local pts = #ids
							local dDPS = core.pctDelta(fVal, baseFastVal)
							local dEHP = core.pctDelta(fEhp, baseFastEHP)
							table.insert(weakest, {
								nodeId = id,
								name = node.dn or tostring(id),
								stats = table.concat(node.sd or {}, "; "),
								points = pts,
								dependentIds = ids,
								dPrimaryMetric = core.roundNum(dDPS, 2),
								dWithIgniteDPS = core.roundNum(dDPS, 2),
								dIgniteDPS = core.roundNum(dDPS, 2),
								dTotalEHP = core.roundNum(dEHP, 2),
								dPhysMaxHit = core.roundNum(core.pctDelta(rOut.PhysicalMaximumHitTaken, baseRepWs.PhysicalMaximumHitTaken), 2),
								dFireMaxHit = core.roundNum(core.pctDelta(rOut.FireMaximumHitTaken, baseRepWs.FireMaximumHitTaken), 2),
								dpsPerPoint = core.roundNum(dDPS / pts, 2),
								reqsOk = (rOut.Str or 0) >= (rOut.ReqStr or 0) and (rOut.Dex or 0) >= (rOut.ReqDex or 0) and (rOut.Int or 0) >= (rOut.ReqInt or 0),
							})
						end
					end
				end
			end
		end
	end
	fastEv.cleanup()
	table.sort(weakest, function(a, b)
		if a.reqsOk ~= b.reqsOk then return a.reqsOk end
		if a.dpsPerPoint ~= b.dpsPerPoint then return a.dpsPerPoint > b.dpsPerPoint end
		return a.dTotalEHP > b.dTotalEHP
	end)
	local weakestTop = {}
	for i = 1, math.min(12, #weakest) do table.insert(weakestTop, weakest[i]) end
	result.passiveTree = {
		bestUnallocated = bestUnalloc,
		bestUnallocatedEHP = bestEHP,
		weakestAllocated = weakestTop,
	}
end)

-- 5. Universal Gem Level/Quality & 1-for-1 Support Optimization (fast algebraic sweep)
safeRun("scanGems", function()
	local pmName = baseState.primaryMetric and baseState.primaryMetric.name or "CombinedDPS"
	local levelQuality = {}
	local targetIndices = {}
	local seenIdx = {}
	local function addTarget(idx)
		if idx and not seenIdx[idx] then seenIdx[idx] = true table.insert(targetIndices, idx) end
	end
	addTarget(baseState.bestSkillGroupIndex)
	for _, c in ipairs(baseState.combos or {}) do
		addTarget(c.setupGroupIndex)
		addTarget(c.detonatorGroupIndex)
	end
	for _, s in ipairs(baseState.skills or {}) do
		if not s.isDefault and #s.gems >= 1 then addTarget(s.groupIndex) end
	end

	for _, gIdx in ipairs(targetIndices) do
		local group = build.skillsTab.socketGroupList[gIdx]
		local ag = core.getGroupPrimaryActiveGem(group)
		if ag then
			local gName = core.getGroupSkillName(group)
			local origL, origC, origQ = ag.level or 1, ag.corruptLevel or 0, ag.quality or 0
			local effL = origL + origC
			local tests = {}
			if effL < 20 then table.insert(tests, { label = "EffLv " .. effL .. " -> 20", level = 20, corruptLevel = 0, quality = origQ }) end
			if effL < 21 then table.insert(tests, { label = "EffLv " .. effL .. " -> 21", level = 20, corruptLevel = 1, quality = origQ }) end
			if origQ < 20 then table.insert(tests, { label = "Quality " .. origQ .. "% -> 20%", level = origL, corruptLevel = origC, quality = 20 }) end
			for _, t in ipairs(tests) do
				ag.level, ag.corruptLevel, ag.quality = t.level, t.corruptLevel, t.quality
				build.skillsTab:ProcessSocketGroup(group)
				local st = core.evaluateBuildState({ fast = true, skipDefence = true, skillGroupIndices = evalGroups, metricRef = baseState.primaryMetric })
				local dPM = core.roundNum(core.pctDelta(st.primaryMetric.value, baseMetricVal), 2)
				table.insert(levelQuality, {
					groupIndex = gIdx,
					gemName = gName,
					test = t.label,
					dPrimaryMetric = dPM,
					dWithIgniteDPS = dPM,
					dIgniteDPS = dPM,
				})
			end
			ag.level, ag.corruptLevel, ag.quality = origL, origC, origQ
			build.skillsTab:ProcessSocketGroup(group)
		end
	end

	local fastOpts = { nodeAlloc = true, requirementsItems = true, requirementsGems = true, skipEHP = true }
	local function scanGroupSupports(gIdx)
		local group = build.skillsTab.socketGroupList[gIdx]
		if not group then return nil end
		local currentSupports, supIndices = {}, {}
		for idx, g in ipairs(group.gemList or {}) do
			local gGe = g.grantedEffect or (g.gemData and g.gemData.grantedEffect)
			if gGe and gGe.support then table.insert(supIndices, idx) end
		end
		local scope = nil
		if baseState.primaryMetric and baseState.primaryMetric.setupGroupIndex == gIdx then scope = "setup"
		elseif baseState.primaryMetric and baseState.primaryMetric.detonatorGroupIndex == gIdx then scope = "detonator" end
		local fastEv = core.createFastMetricEvaluator(baseState, { scope = scope })
		local baseFastVal = fastEv.eval(nil, fastOpts)
		if (baseFastVal or 0) <= 0 then baseFastVal = baseMetricVal end

		local existingIds, famToSlots = {}, {}
		for _, idx in ipairs(supIndices) do
			local g = group.gemList[idx]
			if g and g.gemData then
				existingIds[g.gemId] = true
				existingIds[g.gemData.name] = true
				for _, fam in ipairs((g.gemData.grantedEffect and g.gemData.grantedEffect.gemFamily) or {}) do
					famToSlots[fam] = famToSlots[fam] or {}
					table.insert(famToSlots[fam], idx)
				end
			end
			if g and g.enabled ~= false then
				g.enabled = false
				build.skillsTab:ProcessSocketGroup(group)
				local okW, wVal = pcall(fastEv.eval, nil, fastOpts)
				g.enabled = true
				build.skillsTab:ProcessSocketGroup(group)
				local mPct = okW and wVal and core.roundNum(core.pctDelta(baseFastVal, wVal), 2) or 0
				local lossPct = okW and wVal and core.pctDelta(wVal, baseFastVal) or 0
				table.insert(currentSupports, {
					slotPos = idx,
					name = (g.gemData and g.gemData.name) or g.nameSpec or "?",
					morePrimaryMetric = mPct,
					moreWithIgniteDPS = mPct,
					moreIgniteDPS = mPct,
					lossPct = lossPct,
				})
			end
		end

		local pGe = core.getPrimaryGrantedEffect(group, core.getGroupPrimaryActiveGem(group))
		local activeSkill = nil
		for _, ds in ipairs(group.displaySkillList or {}) do
			if ds.activeEffect and ds.activeEffect.grantedEffect == pGe then activeSkill = ds break end
		end
		if not activeSkill and group.displaySkillList then activeSkill = group.displaySkillList[group.mainActiveSkill or 1] end

		local cands = {}
		if activeSkill then
			local extraSlot = #(group.gemList or {}) + 1
			local origExtra = group.gemList[extraSlot]
			for gemId, gd in pairs(build.data.gems or {}) do
				local ge = gd.grantedEffect
				if ge and ge.support and not ge.hidden and not ge.fromItem and not ge.fromTree and not gd.uniqueTriggered
					and not existingIds[gemId] and not existingIds[gd.name]
					and calcLib.canGrantedEffectSupportActiveSkill(ge, activeSkill) then
					local conflictSlots = {}
					local seenCS = {}
					for _, fam in ipairs(ge.gemFamily or {}) do
						for _, sIdx in ipairs(famToSlots[fam] or {}) do
							if not seenCS[sIdx] then seenCS[sIdx] = true table.insert(conflictSlots, sIdx) end
						end
					end
					local newGem = {
						level = gd.naturalMaxLevel or 1, corruptLevel = 0, quality = 0, count = 1, enabled = true,
						enableGlobal1 = true, enableGlobal2 = true, gemId = gemId, nameSpec = gd.name,
						skillId = gd.grantedEffectId, gemData = gd, statSet = {}, statSetCalcs = {},
					}
					if #conflictSlots == 0 then
						group.gemList[extraSlot] = newGem
						build.skillsTab:ProcessSocketGroup(group)
						local okS, fVal = pcall(fastEv.eval, nil, fastOpts)
						group.gemList[extraSlot] = origExtra
						if okS and fVal and fVal > 0 then
							local mult = fVal / math.max(baseFastVal, 1e-6)
							for _, cs in ipairs(currentSupports) do
								local remF = 1 + (cs.lossPct or 0) / 100
								local dPM = core.roundNum((mult * remF - 1) * 100, 2)
								if dPM > 0.25 then
									table.insert(cands, {
										name = cs.name .. " -> " .. gd.name,
										fromSupport = cs.name,
										toSupport = gd.name,
										dPrimaryMetric = dPM,
										dWithIgniteDPS = dPM,
										dIgniteDPS = dPM,
									})
								end
							end
							if #supIndices < 5 then
								local dPM = core.roundNum((mult - 1) * 100, 2)
								if dPM > 0.25 then
									table.insert(cands, {
										name = "(Empty Link) -> " .. gd.name,
										fromSupport = "(Empty Link)",
										toSupport = gd.name,
										dPrimaryMetric = dPM,
										dWithIgniteDPS = dPM,
										dIgniteDPS = dPM,
									})
								end
							end
						end
					elseif #conflictSlots == 1 then
						local sIdx = conflictSlots[1]
						local origG = group.gemList[sIdx]
						local origName = (origG.gemData and origG.gemData.name) or origG.nameSpec
						group.gemList[sIdx] = newGem
						build.skillsTab:ProcessSocketGroup(group)
						local okS, fVal = pcall(fastEv.eval, nil, fastOpts)
						group.gemList[sIdx] = origG
						if okS and fVal and fVal > 0 then
							local dPM = core.roundNum(((fVal / math.max(baseFastVal, 1e-6)) - 1) * 100, 2)
							if dPM > 0.25 then
								table.insert(cands, {
									name = origName .. " -> " .. gd.name,
									fromSupport = origName,
									toSupport = gd.name,
									dPrimaryMetric = dPM,
									dWithIgniteDPS = dPM,
									dIgniteDPS = dPM,
								})
							end
						end
					end
				end
			end
			group.gemList[extraSlot] = origExtra
			build.skillsTab:ProcessSocketGroup(group)
		end
		fastEv.cleanup()
		table.sort(cands, function(a, b) return (a.dPrimaryMetric or 0) > (b.dPrimaryMetric or 0) end)
		local topSwaps = {}
		for i = 1, math.min(15, #cands) do table.insert(topSwaps, cands[i]) end
		return currentSupports, topSwaps
	end

	local primIdx = (baseState.primaryMetric and baseState.primaryMetric.setupGroupIndex) or baseState.bestSkillGroupIndex
	local curSups, bestSwaps = scanGroupSupports(primIdx)
	local secondarySkills = {}
	for _, gIdx in ipairs(evalGroups) do
		if gIdx ~= primIdx then
			local cs, bs = scanGroupSupports(gIdx)
			if cs then
				table.insert(secondarySkills, {
					groupIndex = gIdx,
					skillName = core.getGroupSkillName(build.skillsTab.socketGroupList[gIdx]),
					currentSupports = cs,
					bestExtraSupports = bs,
				})
			end
		end
	end

	result.gems = {
		levelQuality = levelQuality,
		currentSupports = curSups or {},
		bestFifthOrSwapSupports = bestSwaps or {},
		weaponSetChecks = {},
		secondarySkills = secondarySkills,
	}
end)

-- 6. Headless TradeQueryGenerator
safeRun("generateTradeQueries", function()
	LoadModule("Classes/TradeQuery")
	LoadModule("Classes/TradeQueryGenerator")
	local tq = new("TradeQuery"):TradeQuery(build.itemsTab)
	local qg = new("TradeQueryGenerator"):TradeQueryGenerator(tq)
	qg:InitMods()

	local modIdToText = {}
	for _, catTbl in pairs(qg.modData or {}) do
		if type(catTbl) == "table" then
			for _, entry in pairs(catTbl) do
				if type(entry) == "table" and entry.tradeMod and entry.tradeMod.id and entry.tradeMod.text then
					modIdToText[entry.tradeMod.id] = entry.tradeMod.text
				end
			end
		end
	end

	-- Weights come from the build's own primary metric (the oil + detonator combo included), not from PoB2's main skill:
	-- the generator only needs an output table holding the stats named in statWeights.
	local tradeGroupIdx = tonumber(options.mainSocketGroup)
	local fastEv = core.createFastMetricEvaluator(baseState, tradeGroupIdx and { groupIndex = tradeGroupIdx, metric = "CombinedDPS" } or nil)
	local fastOpts = { nodeAlloc = true, requirementsItems = false, requirementsGems = true, skipEHP = false }
	-- What each tested mod does to damage and to EHP on their own; the generator only keeps the weighted sum
	local effects, basePair = {}, nil
	local function modKey(text) return (tostring(text):lower():gsub("[%d%.#%+%-%(%)]", ""):gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")) end
	local function calcFunc(override)
		local val, minEHP = fastEv.eval(override, fastOpts)
		local line = override.repItem and override.repItem.explicitModLines and override.repItem.explicitModLines[1]
		if override.repItem and not line then
			basePair = { val or 0, minEHP or 0 } -- the empty item every mod is measured on
		elseif line and line.custom and basePair then
			effects[modKey(line.line)] = { core.pctDelta(val or 0, basePair[1]), core.pctDelta(minEHP or 0, basePair[2]) }
		end
		return { CombinedDPS = val or 0, TotalEHP = minEHP or 0 }
	end
	local baseOut = calcFunc({})
	local calcsTab = build.calcsTab
	calcsTab.GetMiscCalculator = function() return calcFunc, baseOut end

	local MODE_WEIGHTS = {
		dps = { 1.0, 0.1 },
		balanced = { 1.0, 0.5 },
		tank = { 0.4, 1.0 },
	}
	local mw = MODE_WEIGHTS[options.mode or "balanced"] or MODE_WEIGHTS.balanced
	local statWeights = { { stat = "CombinedDPS", weightMult = mw[1] }, { stat = "TotalEHP", weightMult = mw[2] } }

	local tradeHelpers = LoadModule("Classes/TradeHelpers")
	local function runSlotQuery(slot, isJewel)
		local item = build.itemsTab.items[slot.selItemId]
		local entry = { slotName = slot.slotName, itemName = item.name or item.baseName, baseName = item.baseName, rarity = item.rarity, topWeights = {} }
		entry.category = tradeHelpers.getTradeCategory(slot.slotName, item)
		qg.lastMaxPrice, qg.lastMaxPriceTypeIndex, qg.lastMaxLevel, qg.tradeTypeIndex = nil, nil, nil, 1
		qg.modWeights = {}
		effects = {}
		local capturedErr
		qg.requesterCallback = function(_, _, errMsg) capturedErr = errMsg end
		qg:StartQuery(slot, {
			jewelType = isJewel and (item.base and item.base.subType == "Radius" and "Radius" or "Base") or nil,
			includeCorrupted = false, includeMirrored = false, includeRunes = false, statWeights = statWeights,
		})
		while qg.calcContext and qg.calcContext.co do qg:OnFrame() end
		entry.error = capturedErr
		for i = 1, math.min(40, #(qg.modWeights or {})) do
			local w = qg.modWeights[i]
			local e = effects[modKey((modIdToText[w.tradeModId] or ""):gsub("%(Local%)", ""))] or {}
			table.insert(entry.topWeights, {
				id = w.tradeModId,
				label = modIdToText[w.tradeModId] or w.tradeModId,
				weight = core.roundNum(w.weight or 0, 3),
				typicalGainPct = core.roundNum((w.meanStatDiff or 0) / 10, 2),
				damagePct = e[1] and core.roundNum(e[1], 2),
				ehpPct = e[2] and core.roundNum(e[2], 2),
			})
		end
		if #entry.topWeights == 0 and not entry.error then entry.error = "No mod on this slot improves the build" end
		return entry
	end

	-- Mods the build must avoid: put each strong mod on the equipped item and see whether a new hazard appears.
	-- Testing on the item itself matters: fire damage on a weapon stays on that weapon, on a ring it reaches every attack.
	local hazardGroups = {}
	do
		local pm = baseState.primaryMetric or {}
		for _, idx in ipairs({ pm.setupGroupIndex or false, pm.detonatorGroupIndex or false, baseState.bestSkillGroupIndex or false }) do
			if idx then table.insert(hazardGroups, idx) end
		end
	end
	local function currentHazards()
		local st = core.evaluateBuildState({ fast = true, skipDefence = true, skillGroupIndices = hazardGroups, metricRef = baseState.primaryMetric })
		local found = {}
		for _, h in ipairs(st.hazards or {}) do found[h.code .. ":" .. tostring(h.skillName)] = h end
		return found
	end
	local knownHazards = currentHazards()
	local function newHazard()
		for key, h in pairs(currentHazards()) do
			if not knownHazards[key] then return h end
		end
	end
	local function sampleLine(label)
		local n = 0
		local line = label:gsub("#", function()
			n = n + 1
			return n == 1 and "20" or "35"
		end)
		return (line:gsub("^20 to ", "+20 to "):gsub("^20%% to ", "+20%% to "))
	end
	local function withItemLine(slot, line, fn)
		local origId = slot.selItemId
		local item = build.itemsTab.items[origId]
		local log = core.applyMutations({ replaceItems = { { slotName = slot.slotName, rawText = item:BuildRaw() .. "\n" .. line } } })
		local res = #log.errors == 0 and fn() or nil
		slot:SetSelItemId(origId)
		build.itemsTab:PopulateSlots()
		build.itemsTab:UpdateSockets()
		return res
	end

	-- Supports that would clear a hazard on the skill it hits
	local function sharesFamily(ge, families)
		for _, fam in ipairs(ge.gemFamily or {}) do
			if families[fam] then return true end
		end
		return false
	end
	local function findFixes(hazard)
		local fixes = {}
		for _, group in ipairs(build.skillsTab.socketGroupList or {}) do
			if group.enabled ~= false and core.getGroupSkillName(group) == hazard.skillName then
				local pos, have, families = nil, {}, {}
				for idx, g in ipairs(group.gemList) do
					local ge = g.gemData and g.gemData.grantedEffect
					if ge and ge.support then
						pos = idx
						have[g.gemData.name] = true
						for _, fam in ipairs(ge.gemFamily or {}) do families[fam] = true end
					end
				end
				local pGe = core.getPrimaryGrantedEffect(group, core.getGroupPrimaryActiveGem(group))
				local active = nil
				for _, ds in ipairs(group.displaySkillList or {}) do
					if ds.activeEffect and ds.activeEffect.grantedEffect == pGe then active = ds break end
				end
				if active and pos then
					local orig = group.gemList[pos]
					for gemId, gd in pairs(build.data.gems or {}) do
						local ge = gd.grantedEffect
						if ge and ge.support and not ge.hidden and not ge.fromItem and not ge.fromTree and not gd.uniqueTriggered
							and not have[gd.name] and not sharesFamily(ge, families) and calcLib.canGrantedEffectSupportActiveSkill(ge, active) then
							group.gemList[pos] = {
								level = gd.naturalMaxLevel or 1, corruptLevel = 0, quality = 0, count = 1, enabled = true,
								enableGlobal1 = true, enableGlobal2 = true, gemId = gemId, nameSpec = gd.name,
								skillId = gd.grantedEffectId, gemData = gd, statSet = {}, statSetCalcs = {},
							}
							build.skillsTab:ProcessSocketGroup(group)
							if not newHazard() then table.insert(fixes, { name = gd.name, description = ge.description }) end
						end
					end
					group.gemList[pos] = orig
					build.skillsTab:ProcessSocketGroup(group)
				end
				break
			end
		end
		table.sort(fixes, function(x, y) return x.name < y.name end)
		return fixes
	end

	result.hazardFixes = {}
	local hazardCache = {}
	local function flagHazards(slot, entry)
		-- Outside weapons a mod reaches the whole build, so one test per wording is enough for every slot
		local prefix = (entry.category:match("^weapon") and entry.category or "gear") .. "|"
		local labels, seen = {}, {}
		for i = 1, math.min(14, #entry.topWeights) do
			local label = entry.topWeights[i].label:lower()
			if hazardCache[prefix .. label] == nil and not seen[label] then
				seen[label] = true
				table.insert(labels, entry.topWeights[i].label)
			end
		end
		-- Test all mods at once and split only when something turns up: most slots need a single evaluation
		local function test(from, to)
			if from > to then return end
			local lines = {}
			for i = from, to do table.insert(lines, sampleLine(labels[i])) end
			local code = withItemLine(slot, table.concat(lines, "\n"), function()
				local h = newHazard()
				if h and from == to and not result.hazardFixes[h.code] then
					result.hazardFixes[h.code] = { skillName = h.skillName, supports = findFixes(h) }
				end
				return h and h.code
			end)
			if not code or from == to then
				for i = from, to do hazardCache[prefix .. labels[i]:lower()] = code or false end
				return
			end
			local mid = math.floor((from + to) / 2)
			test(from, mid)
			test(mid + 1, to)
		end
		test(1, #labels)
		for _, w in ipairs(entry.topWeights) do w.hazard = hazardCache[prefix .. w.label:lower()] or nil end
	end

	local wantedSlots = nil
	if type(options.tradeSlots) == "table" and #options.tradeSlots > 0 then
		wantedSlots = {}
		for _, name in ipairs(options.tradeSlots) do wantedSlots[tostring(name):lower()] = true end
	end
	local function isWanted(slotName)
		if not wantedSlots then return true end
		local low = slotName:lower()
		return wantedSlots[low] or wantedSlots[(low:gsub("%s+%d+$", ""))] or (low:match("^weapon") and wantedSlots["weapon"]) or false
	end

	-- One jewel socket is searched per run: the named one, otherwise the socket whose jewel does the least
	local worstJewel, worstLoss = nil, nil
	for _, sc in ipairs(result.slotContributions) do
		if sc.nodeId and sc.rarity ~= "UNIQUE" then
			local loss = math.abs(sc.dPrimaryMetric or 0) * mw[1] + math.abs(sc.dTotalEHP or 0) * mw[2]
			local named = wantedSlots and wantedSlots[sc.slotName:lower()]
			if named then loss = -1 end
			if isWanted(sc.slotName) and (not worstLoss or loss < worstLoss) then worstJewel, worstLoss = sc.slotName, loss end
		end
	end

	-- Slots with their own settings in the search config count as asked for by name
	local configured = {}
	for _, name in ipairs(type(options.configuredSlots) == "table" and options.configuredSlots or {}) do configured[tostring(name):lower()] = true end
	result.skippedSlots = {}
	local toCheck = {}
	local equipped = {}

	for _, entry in ipairs(core.collectEquippedSlots()) do
		local name = entry.slot.slotName
		equipped[name:lower()] = true
		local searchable = not (name:match("^Flask") or name:match("^Charm"))
		-- A unique usually defines the build, so it is only searched when the slot is asked for by name
		if searchable and entry.item.rarity == "UNIQUE" and isWanted(name) and not entry.isJewel
			and not (wantedSlots and wantedSlots[name:lower()]) and not configured[name:lower()] then
			searchable = false
			table.insert(result.skippedSlots, { slotName = name, reason = "a unique is equipped (" .. tostring(entry.item.name) .. "); name the slot to search it anyway" })
		end
		if entry.item.rarity == "UNIQUE" and entry.isJewel and not (wantedSlots and wantedSlots[name:lower()]) then searchable = false end
		if entry.isJewel then searchable = searchable and name == worstJewel end
		if searchable and isWanted(name) then
			local query = runSlotQuery(entry.slot, entry.isJewel)
			table.insert(result.tradeQueries, query)
			if #(entry.item.sockets or {}) > 0 then query.runeCover = core.repairRunes(entry.item, build.characterLevel or 100) end
			if query.category then table.insert(toCheck, { slot = entry.slot, query = query }) end
		end
	end
	for _, list in ipairs({ options.tradeSlots or {}, options.configuredSlots or {} }) do
		for _, name in ipairs(list) do
			local low = tostring(name):lower()
			local hasGroup = false
			for slotName in pairs(equipped) do
				if slotName == low or slotName:gsub("%s+%d+$", "") == low or (low == "weapon" and slotName:match("^weapon")) then hasGroup = true end
			end
			if not hasGroup and not equipped["!" .. low] then
				equipped["!" .. low] = true
				table.insert(result.skippedSlots, { slotName = name, reason = "nothing is equipped there, so there is nothing to compare with" })
			end
		end
	end
	calcsTab.GetMiscCalculator = nil
	fastEv.cleanup()
	for _, c in ipairs(toCheck) do flagHazards(c.slot, c.query) end
end)

core.writeFile(outJsonPath, dkjson.encode(result, { indent = true }))
print("Analysis written to " .. outJsonPath)
