-- Pure-Lua/LuaJIT compatibility shim for luautf8 (`require("lua-utf8")`).
-- Implements the functions used by Path of Building (PoE2) headless mode.

local M = {}

local byte = string.byte
local char = string.char
local sub = string.sub
local concat = table.concat

-- Return byte length of UTF-8 sequence starting at byte `b`
local function charSize(b)
	if not b then return 0 end
	if b < 0x80 then return 1 end
	if b >= 0xF0 then return 4 end
	if b >= 0xE0 then return 3 end
	if b >= 0xC0 then return 2 end
	return 1 -- continuation/invalid byte fallback
end

-- Decode UTF-8 codepoint starting at byte offset `pos`
local function decodeAt(s, pos)
	local b1 = byte(s, pos)
	if not b1 then return nil, pos end
	if b1 < 0x80 then
		return b1, pos + 1
	elseif b1 < 0xC0 then
		return b1, pos + 1
	elseif b1 < 0xE0 then
		local b2 = byte(s, pos + 1) or 0x80
		return ((b1 - 0xC0) * 64) + (b2 - 0x80), pos + 2
	elseif b1 < 0xF0 then
		local b2 = byte(s, pos + 1) or 0x80
		local b3 = byte(s, pos + 2) or 0x80
		return ((b1 - 0xE0) * 4096) + ((b2 - 0x80) * 64) + (b3 - 0x80), pos + 3
	else
		local b2 = byte(s, pos + 1) or 0x80
		local b3 = byte(s, pos + 2) or 0x80
		local b4 = byte(s, pos + 3) or 0x80
		return ((b1 - 0xF0) * 262144) + ((b2 - 0x80) * 4096) + ((b3 - 0x80) * 64) + (b4 - 0x80), pos + 4
	end
end

-- Split UTF-8 string into codepoint byte slices
local function splitChars(s)
	local chars = {}
	local i = 1
	local n = #s
	while i <= n do
		local sz = charSize(byte(s, i))
		local nextI = i + sz
		if nextI - 1 > n then nextI = n + 1 end
		chars[#chars + 1] = sub(s, i, nextI - 1)
		i = nextI
	end
	return chars
end

function M.reverse(s)
	if type(s) ~= "string" then s = tostring(s) end
	local chars = splitChars(s)
	local n = #chars
	local out = {}
	for i = n, 1, -1 do
		out[#out + 1] = chars[i]
	end
	return concat(out)
end

-- Advance or step back over UTF-8 codepoints (matches luautf8.next(s [, idx [, step]]))
function M.next(s, idx, step)
	local n = #s
	step = step or 1
	if step == 0 then
		idx = idx or 1
		if idx < 0 then idx = n + 1 + idx end
		if idx < 1 or idx > n then return nil end
		while idx > 1 do
			local b = byte(s, idx)
			if b < 0x80 or b >= 0xC0 then break end
			idx = idx - 1
		end
		local cp = decodeAt(s, idx)
		return idx, cp
	end

	if step > 0 then
		local pos = idx
		if not pos then
			pos = 1
		else
			if pos < 0 then pos = n + 1 + pos end
			if pos < 1 then pos = 1 end
			-- advance `step` chars from pos
			local count = 0
			while count < step and pos <= n do
				pos = pos + charSize(byte(s, pos))
				count = count + 1
			end
			if pos > n then return nil end
			local cp = decodeAt(s, pos)
			return pos, cp
		end
		-- when idx is nil and step > 0, start at 1 and step (step-1) times
		local count = 1
		while count < step and pos <= n do
			pos = pos + charSize(byte(s, pos))
			count = count + 1
		end
		if pos > n then return nil end
		local cp = decodeAt(s, pos)
		return pos, cp
	else
		-- step < 0: step backwards
		local pos = idx
		if not pos then
			pos = n + 1
		elseif pos < 0 then
			pos = n + 1 + pos
		end
		local count = 0
		local target = -step
		while count < target and pos > 1 do
			pos = pos - 1
			while pos > 1 do
				local b = byte(s, pos)
				if b < 0x80 or b >= 0xC0 then break end
				pos = pos - 1
			end
			count = count + 1
		end
		if count < target or pos < 1 or pos > n then return nil end
		local cp = decodeAt(s, pos)
		return pos, cp
	end
end

function M.len(s, i, j)
	if type(s) ~= "string" then s = tostring(s) end
	local n = #s
	i = i or 1
	j = j or n
	if i < 0 then i = n + 1 + i end
	if j < 0 then j = n + 1 + j end
	if i < 1 then i = 1 end
	if j > n then j = n end
	local count = 0
	local pos = i
	while pos <= j do
		pos = pos + charSize(byte(s, pos))
		count = count + 1
	end
	return count
end

function M.sub(s, i, j)
	if type(s) ~= "string" then s = tostring(s) end
	local chars = splitChars(s)
	local total = #chars
	i = i or 1
	j = j or total
	if i < 0 then i = total + 1 + i end
	if j < 0 then j = total + 1 + j end
	if i < 1 then i = 1 end
	if j > total then j = total end
	if i > j then return "" end
	return concat(chars, "", i, j)
end

function M.find(s, pattern, init, plain)
	return string.find(s, pattern, init, plain)
end

function M.gsub(s, pattern, repl, n)
	return string.gsub(s, pattern, repl, n)
end

function M.match(s, pattern, init)
	return string.match(s, pattern, init)
end

function M.gmatch(s, pattern)
	return string.gmatch(s, pattern)
end

function M.lower(s)
	return string.lower(s)
end

function M.upper(s)
	return string.upper(s)
end

function M.byte(s, i, j)
	return string.byte(s, i, j)
end

function M.char(...)
	return string.char(...)
end

function M.rep(s, n, sep)
	if sep then
		local t = {}
		for i = 1, n do t[i] = s end
		return concat(t, sep)
	end
	return string.rep(s, n)
end

function M.format(fmt, ...)
	return string.format(fmt, ...)
end

return M
