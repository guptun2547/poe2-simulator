#!/usr/bin/env python3
"""Idempotently desugar non-standard Lua extensions in vendor/PathOfBuilding-PoE2/src for standard LuaJIT 2.1."""

from __future__ import annotations

import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from pob_common import POB_SRC_DIR as SRC_DIR, find_luajit

PATCHES: dict[str, list[tuple[str, str]]] = {
    "Classes/CompareBuySimilar.lua": [
        (
            '\t\ttradeName = (tradeName:match("^(.-)%s+%d+$") or tradeName)?.:lower()',
            '\t\tlocal _tn = tradeName:match("^(.-)%s+%d+$") or tradeName\n\t\ttradeName = _tn and _tn:lower()',
        ),
        (
            '\turl ..= "/" .. encodedLeague',
            '\turl = url .. "/" .. encodedLeague',
        ),
        (
            '\turl ..= "/" .. tradeHelpers.B64GzipEncode(queryJson)',
            '\turl = url .. "/" .. tradeHelpers.B64GzipEncode(queryJson)',
        ),
    ],
    "Classes/GemTooltip.lua": [
        (
            '\tlocal isSupport = displayInstance.gemData?.gemType == "Support"',
            '\tlocal isSupport = (displayInstance.gemData and displayInstance.gemData.gemType) == "Support"',
        ),
    ],
    "Classes/Item.lua": [
        (
            "const affixFlags = itemLib.affixFlags",
            "local affixFlags = itemLib.affixFlags",
        ),
        (
            "\t\t\t\t\tif modId:match(\"^HandWraps\") and not self.name:match(\"Fists of Stone\") then\n\t\t\t\t\t\tcontinue\n\t\t\t\t\tend\n\t\t\t\t\tif modData.affix == modName then\n\t\t\t\t\t\tif self:GetModSpawnWeight(modData) > 0 then\n\t\t\t\t\t\t\tif modData.type == \"Prefix\" then\n\t\t\t\t\t\t\t\tt_insert(self.pendingAffixList, { modId = modId, table = self.prefixes })\n\t\t\t\t\t\t\telseif modData.type == \"Suffix\" then\n\t\t\t\t\t\t\t\tt_insert(self.pendingAffixList, { modId = modId, table = self.suffixes })\n\t\t\t\t\t\t\tend\n\t\t\t\t\t\telse\n\t\t\t\t\t\t\t-- Conqueror mods can't natively spawn on items, so we'll use those if we don't find a match otherwise\n\t\t\t\t\t\t\tif modData.type == \"Prefix\" then\n\t\t\t\t\t\t\t\tt_insert(backupAffixList, { modId = modId, table = self.prefixes })\n\t\t\t\t\t\t\telseif modData.type == \"Suffix\" then\n\t\t\t\t\t\t\t\tt_insert(backupAffixList, { modId = modId, table = self.suffixes })\n\t\t\t\t\t\t\tend\n\t\t\t\t\t\tend\n\t\t\t\t\tend\n\t\t\t\tend",
            "\t\t\t\t\tif modId:match(\"^HandWraps\") and not self.name:match(\"Fists of Stone\") then\n\t\t\t\t\t\tgoto continue_affix_787\n\t\t\t\t\tend\n\t\t\t\t\tif modData.affix == modName then\n\t\t\t\t\t\tif self:GetModSpawnWeight(modData) > 0 then\n\t\t\t\t\t\t\tif modData.type == \"Prefix\" then\n\t\t\t\t\t\t\t\tt_insert(self.pendingAffixList, { modId = modId, table = self.prefixes })\n\t\t\t\t\t\t\telseif modData.type == \"Suffix\" then\n\t\t\t\t\t\t\t\tt_insert(self.pendingAffixList, { modId = modId, table = self.suffixes })\n\t\t\t\t\t\t\tend\n\t\t\t\t\t\telse\n\t\t\t\t\t\t\t-- Conqueror mods can't natively spawn on items, so we'll use those if we don't find a match otherwise\n\t\t\t\t\t\t\tif modData.type == \"Prefix\" then\n\t\t\t\t\t\t\t\tt_insert(backupAffixList, { modId = modId, table = self.prefixes })\n\t\t\t\t\t\t\telseif modData.type == \"Suffix\" then\n\t\t\t\t\t\t\t\tt_insert(backupAffixList, { modId = modId, table = self.suffixes })\n\t\t\t\t\t\t\tend\n\t\t\t\t\t\tend\n\t\t\t\t\tend\n\t\t\t\t\t::continue_affix_787::\n\t\t\t\tend",
        ),
        (
            "disabledRuneLines[strippedModLine] -= 1",
            "disabledRuneLines[strippedModLine] = disabledRuneLines[strippedModLine] - 1",
        ),
        (
            "\t\t\t\tif self:UsesVersionedOrGroupedVariants() and not self:CheckModLineVariant(modMagnitudeMod.sourceLine) then\n\t\t\t\t\tcontinue\n\t\t\t\tend",
            "\t\t\t\tif self:UsesVersionedOrGroupedVariants() and not self:CheckModLineVariant(modMagnitudeMod.sourceLine) then\n\t\t\t\t\tgoto continue_mag_outer\n\t\t\t\tend",
        ),
        (
            "\t\t\t\t\t\tif self:GetModLineVariantCount(mod) == 0 or mod.unscalable then\n\t\t\t\t\t\t\tcontinue\n\t\t\t\t\t\tend",
            "\t\t\t\t\t\tif self:GetModLineVariantCount(mod) == 0 or mod.unscalable then\n\t\t\t\t\t\t\tgoto continue_mag_inner\n\t\t\t\t\t\tend",
        ),
        (
            "\t\t\t\t\t\t\tif modList then\n\t\t\t\t\t\t\t\tmod.displayValueScalar = 1\n\t\t\t\t\t\t\t\tmod.modList = modList\n\t\t\t\t\t\t\t\tmod.extra = extra\n\t\t\t\t\t\t\tend\n\t\t\t\t\t\tend\n\t\t\t\t\tend\n\t\t\t\tend\n\t\t\tend",
            "\t\t\t\t\t\t\tif modList then\n\t\t\t\t\t\t\t\tmod.displayValueScalar = 1\n\t\t\t\t\t\t\t\tmod.modList = modList\n\t\t\t\t\t\t\t\tmod.extra = extra\n\t\t\t\t\t\t\tend\n\t\t\t\t\t\tend\n\t\t\t\t\t\t::continue_mag_inner::\n\t\t\t\t\tend\n\t\t\t\tend\n\t\t\t\t::continue_mag_outer::\n\t\t\tend",
        ),
        (
            "score += implicitKeys[implicitMatchKey(line)] and 1 or -1",
            "score = score + (implicitKeys[implicitMatchKey(line)] and 1 or -1)",
        ),
        (
            "\t\t\t\tscore += 1\n\t\t\telseif baseLevel > reportedLevel then\n\t\t\t\tscore -= 1",
            "\t\t\t\tscore = score + 1\n\t\t\telseif baseLevel > reportedLevel then\n\t\t\t\tscore = score - 1",
        ),
        (
            "score += value == (base.req[attribute] or 0) and 1 or -1",
            "score = score + (value == (base.req[attribute] or 0) and 1 or -1)",
        ),
        (
            "score += m_abs((weaponData[stat] or 0) - value) < 0.01 and 1 or -1",
            "score = score + (m_abs((weaponData[stat] or 0) - value) < 0.01 and 1 or -1)",
        ),
        (
            "\t\t\tlocal baseTypeId = self.baseTypeIds?.[index]\n\t\t\tif #(data.itemBasesByName[data.itemBases[baseTypeId]?.name] or { }) > 1 then",
            "\t\t\tlocal baseTypeId = self.baseTypeIds and self.baseTypeIds[index]\n\t\t\tlocal _baseName = baseTypeId and data.itemBases[baseTypeId] and data.itemBases[baseTypeId].name\n\t\t\tif #((_baseName and data.itemBasesByName[_baseName]) or { }) > 1 then",
        ),
    ],
    "Classes/ItemsTab.lua": [
        (
            "rows += 1",
            "rows = rows + 1",
        ),
        (
            "y += self.controls.displayItemBaseVariant:IsShown() and 24 or 0",
            "y = y + (self.controls.displayItemBaseVariant:IsShown() and 24 or 0)",
        ),
        (
            "y += self.controls.displayItemVersion:IsShown() and 24 or 0",
            "y = y + (self.controls.displayItemVersion:IsShown() and 24 or 0)",
        ),
    ],
    "Classes/PassiveSpec.lua": [
        (
            "if not self.nodes[nodeId]?.alloc then",
            "if not (self.nodes[nodeId] and self.nodes[nodeId].alloc) then",
        ),
    ],
    "Classes/PassiveTreeView.lua": [
        (
            "connectorHandleQueue.n += 1",
            "connectorHandleQueue.n = connectorHandleQueue.n + 1",
        ),
        (
            "and not (node.name == hoverNode?.name)",
            "and not (node.name == (hoverNode and hoverNode.name))",
        ),
        (
            "if nodeId and not build.spec.nodes[nodeId]?.alloc then",
            "if nodeId and not (build.spec.nodes[nodeId] and build.spec.nodes[nodeId].alloc) then",
        ),
    ],
    "Classes/Tooltip.lua": [
        (
            'if char == "{" then depth += 1 elseif char == "}" then depth -= 1 end',
            'if char == "{" then depth = depth + 1 elseif char == "}" then depth = depth - 1 end',
        ),
        (
            "closeBrace += 1",
            "closeBrace = closeBrace + 1",
        ),
        (
            'for _ in text:sub(1, tagStart - 1):gmatch("\\n") do line += 1 end',
            'for _ in text:sub(1, tagStart - 1):gmatch("\\n") do line = line + 1 end',
        ),
        (
            'for _ in text:sub(tagStart, closeBrace - 1):gmatch("\\n") do lastLine += 1 end',
            'for _ in text:sub(tagStart, closeBrace - 1):gmatch("\\n") do lastLine = lastLine + 1 end',
        ),
        (
            "\t\tline += 1\n\tend\nend",
            "\t\tline = line + 1\n\tend\nend",
        ),
    ],
    "Export/Scripts/uModsToText.lua": [
        (
            'prefix ..= "{desecrated}"',
            'prefix = prefix .. "{desecrated}"',
        ),
    ],
    "Modules/BreakdownGraph.lua": [
        (
            "y += dashPxLength + spacingPxLength",
            "y = y + dashPxLength + spacingPxLength",
        ),
        (
            "alpha += m_min(m_max(row + 1 - y, 0), 1)",
            "alpha = alpha + m_min(m_max(row + 1 - y, 0), 1)",
        ),
        (
            "|gd| -> gd.maxDR / 100",
            "function(gd) return gd.maxDR / 100 end",
        ),
        (
            '|v| -> string.format("Hit: %d", v)',
            'function(v) return string.format("Hit: %d", v) end',
        ),
        (
            '|v| -> string.format("DR: %d%%", v * 100)',
            'function(v) return string.format("DR: %d%%", v * 100) end',
        ),
        (
            "|gd| -> gd.maxHit * 4",
            "function(gd) return gd.maxHit * 4 end",
        ),
        (
            "|gd| -> gd.configHit / 10",
            "function(gd) return gd.configHit / 10 end",
        ),
        (
            "|_| -> maxDeflection",
            "function(_) return maxDeflection end",
        ),
        (
            '|v| -> string.format("Enemy Accuracy: %d", v)',
            'function(v) return string.format("Enemy Accuracy: %d", v) end',
        ),
        (
            '|v| -> string.format("Def. Chance: %d%%", v * 100)',
            'function(v) return string.format("Def. Chance: %d%%", v * 100) end',
        ),
        (
            "|gd| -> gd.configAccuracy * 3",
            "function(gd) return gd.configAccuracy * 3 end",
        ),
        (
            "|gd| -> gd.configAccuracy / 10",
            "function(gd) return gd.configAccuracy / 10 end",
        ),
        (
            "|_| -> maxEvasion",
            "function(_) return maxEvasion end",
        ),
        (
            '|v| -> string.format("Dodge Chance: %d%%", v * 100)',
            'function(v) return string.format("Dodge Chance: %d%%", v * 100) end',
        ),
    ],
    "Modules/BuildExportPoE2.lua": [
        (
            "\t\t\tif not activeGem then continue end\n\t\t\tlocal activeId = activeGem.gemData?.gameId\n\t\t\tif activeId then\n\t\t\t\tlocal entry = { id = activeId }\n\t\t\t\tlocal activeText = gemAdditionalText(activeGem, false)\n\t\t\t\tif activeText then entry.additional_text = activeText end\n\t\t\t\tlocal supports = {}\n\t\t\t\tfor _, gem in ipairs(group.gemList) do\n\t\t\t\t\tif gem ~= activeGem and gem.enabled ~= false and gem.gemData?.grantedEffect.support then\n\t\t\t\t\t\tlocal supId = gem.gemData?.gameId",
            "\t\t\tif not activeGem then goto continue_skill_group end\n\t\t\tlocal activeId = activeGem.gemData and activeGem.gemData.gameId\n\t\t\tif activeId then\n\t\t\t\tlocal entry = { id = activeId }\n\t\t\t\tlocal activeText = gemAdditionalText(activeGem, false)\n\t\t\t\tif activeText then entry.additional_text = activeText end\n\t\t\t\tlocal supports = {}\n\t\t\t\tfor _, gem in ipairs(group.gemList) do\n\t\t\t\t\tif gem ~= activeGem and gem.enabled ~= false and gem.gemData and gem.gemData.grantedEffect and gem.gemData.grantedEffect.support then\n\t\t\t\t\t\tlocal supId = gem.gemData and gem.gemData.gameId",
        ),
        (
            '\t\t\telse\n\t\t\t\tConPrintf("[PoE2Export] skipping active gem with no id in group \'%s\'", tostring(group.label or "?"))\n\t\t\tend\n\t\tend\n\tend',
            '\t\t\telse\n\t\t\t\tConPrintf("[PoE2Export] skipping active gem with no id in group \'%s\'", tostring(group.label or "?"))\n\t\t\tend\n\t\tend\n\t\t::continue_skill_group::\n\tend',
        ),
        (
            "specIndex = loadout?.specId,\n\t\t\t\tskillSetId = loadout?.skillSetId,\n\t\t\t\titemSetId = loadout?.itemSetId,",
            "specIndex = loadout and loadout.specId,\n\t\t\t\tskillSetId = loadout and loadout.skillSetId,\n\t\t\t\titemSetId = loadout and loadout.itemSetId,",
        ),
    ],
    "Modules/CalcDefence.lua": [
        (
            'if activeSkill.activeEffect.srcInstance?.nameSpec == "Enduring Legacy"',
            'if (activeSkill.activeEffect.srcInstance and activeSkill.activeEffect.srcInstance.nameSpec) == "Enduring Legacy"',
        ),
        (
            'if breakdown[damageType .. "DamageReduction"]?.graph then',
            'if breakdown[damageType .. "DamageReduction"] and breakdown[damageType .. "DamageReduction"].graph then',
        ),
    ],
    "Modules/CalcOffence.lua": [
        (
            '\t\tconst base = skillModList:Sum("BASE", skillCfg, "CorruptedBlood")\n\t\tconst inc, more = calcLib.mods(skillModList, skillCfg, "CorruptedBlood")\n\t\toutput.CorruptedBlood = base * inc * more\n\t\tconst multiplyByPower = skillModList:Flag(skillCfg, "CorruptedBloodMultiplyByMonsterPower")\n\t\tlocal monsterPower\n\t\tif multiplyByPower then\n\t\t\tmonsterPower = skillModList:Override(skillCfg, "MonsterPower") or skillModList:Sum("BASE", skillCfg, "MonsterPower")\n\t\t\toutput.CorruptedBlood *= monsterPower',
            '\t\tlocal base = skillModList:Sum("BASE", skillCfg, "CorruptedBlood")\n\t\tlocal inc, more = calcLib.mods(skillModList, skillCfg, "CorruptedBlood")\n\t\toutput.CorruptedBlood = base * inc * more\n\t\tlocal multiplyByPower = skillModList:Flag(skillCfg, "CorruptedBloodMultiplyByMonsterPower")\n\t\tlocal monsterPower\n\t\tif multiplyByPower then\n\t\t\tmonsterPower = skillModList:Override(skillCfg, "MonsterPower") or skillModList:Sum("BASE", skillCfg, "MonsterPower")\n\t\t\toutput.CorruptedBlood = output.CorruptedBlood * monsterPower',
        ),
        (
            "|_, key| -> skillCfg.skillCond[key] or cfg.skillCond[key]",
            "function(_, key) return skillCfg.skillCond[key] or cfg.skillCond[key] end",
        ),
    ],
    "Modules/CalcSetup.lua": [
        (
            "limit.count += count",
            "limit.count = limit.count + count",
        ),
    ],
    "Modules/CalcTriggers.lua": [
        (
            "events += chance * (keepExcessEnergy and eventsToMax or m_ceil(eventsToMax - 1e-9))\n\t\taverageCost += chance * (maxEnergy - refund)",
            "events = events + chance * (keepExcessEnergy and eventsToMax or m_ceil(eventsToMax - 1e-9))\n\t\taverageCost = averageCost + chance * (maxEnergy - refund)",
        ),
    ],
    "Modules/ItemTools.lua": [
        (
            "implicitIndex += 1",
            "implicitIndex = implicitIndex + 1",
        ),
    ],
    "Modules/Main.lua": [
        (
            "count += 1",
            "count = count + 1",
        ),
    ],
    "Modules/ModParser.lua": [
        (
            "local skillType = SkillType?.[skillTypeMap[skillTypeMaybe]]",
            "local skillType = SkillType and SkillType[skillTypeMap[skillTypeMaybe]]",
        ),
    ],
}


def apply_patches() -> int:
    modified = 0
    for rel_path, replacements in PATCHES.items():
        path = SRC_DIR / rel_path
        if not path.is_file():
            raise FileNotFoundError(f"Missing target file: {path}")
        text = path.read_text(encoding="utf-8")
        new_text = text
        for old, new in replacements:
            if old in new_text:
                new_text = new_text.replace(old, new)
            elif new in new_text:
                continue
            else:
                raise RuntimeError(f"Target snippet not found in {rel_path}: {old!r}")
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            modified += 1
            print(f"[PATCHED] {rel_path}")
        else:
            print(f"[OK] {rel_path} (already clean)")

    all_lua = sorted(SRC_DIR.rglob("*.lua"))
    # Compile every file in one go; nothing in them runs
    compile_all = 'for name in io.lines() do local ok, err = loadfile(name); if not ok then print(name .. "\\t" .. err) end end'
    res = subprocess.run([find_luajit(), "-e", compile_all], input="\n".join(str(p) for p in all_lua) + "\n", capture_output=True, text=True, check=True)
    failed = [tuple(line.split("\t", 1)) for line in res.stdout.splitlines()]
    print(f"Bytecode check: {len(all_lua) - len(failed)}/{len(all_lua)} files compile")
    if failed:
        for f, err in failed:
            print(f"  [FAIL] {f}: {err}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(apply_patches())
