scriptTitle = "Toy Portal covers"
scriptAuthor = "ToyPortal360"
scriptVersion = 1
scriptDescription = "Chooses what the Disney Infinity covers start: the Toy Portal version (no base needed) or the original game."
scriptIcon = "icon.png"

-- Define script permissions to enable access to libraries
scriptPermissions = { "sql", "filesystem" }

local ORIGINAL = "default.xex"
local TOYPORTAL = "default_toyportal.xex"
-- Disney Infinity 1.0, 2.0 and 3.0 (4256081E, 4256082C, 42560832)
local TITLES = "(1112934430, 1112934444, 1112934450)"

local function games()
	return Sql.ExecuteFetchRows("SELECT Id,Directory,Executable,TitleName,ScanPathId FROM ContentItems WHERE TitleId IN " .. TITLES ..
		" AND Executable IN ('" .. ORIGINAL .. "','" .. TOYPORTAL .. "') ORDER BY TitleId") or {};
end

-- The drive a game is on, as Aurora's own database cleaner finds it.
local function mountpoint(scanPathId)
	for _, p in pairs(Sql.ExecuteFetchRows("SELECT DeviceId FROM ScanPaths WHERE Id == " .. scanPathId) or {}) do
		for _, d in pairs(Sql.ExecuteFetchRows("SELECT MountPoint FROM MountedDevices WHERE DeviceId == \"" .. p.DeviceId .. "\"") or {}) do
			return d.MountPoint;
		end
	end
	return nil;
end

local function summary()
	local text = "";
	for _, g in pairs(games()) do
		text = text .. g.TitleName .. ":  " .. (g.Executable == TOYPORTAL and "Toy Portal" or "original game") .. "\n";
	end
	return text;
end

-- Main entry point to script
function main()
	local now = summary();
	if now == "" then
		Script.ShowMessageBox("Toy Portal covers", "No Disney Infinity game was found in Aurora.", "OK");
		return;
	end
	local ret = Script.ShowMessageBox("Toy Portal covers", "The covers start:\n\n" .. now .. "\nWhat should they start?", "Toy Portal", "Original game", "Cancel");
	if ret.Canceled or (ret.Button ~= 1 and ret.Button ~= 2) then
		return;
	end
	local want = ret.Button == 1 and TOYPORTAL or ORIGINAL;

	local changed, problems = 0, "";
	for _, g in pairs(games()) do
		if g.Executable ~= want then
			local drive = mountpoint(g.ScanPathId);
			if drive ~= nil and not FileSystem.FileExists(drive .. g.Directory .. "\\" .. want) then
				problems = problems .. g.TitleName .. ": " .. want .. " is not in its folder\n";
			elseif Sql.Execute("UPDATE ContentItems SET Executable='" .. want .. "' WHERE Id=" .. g.Id) == false then
				problems = problems .. g.TitleName .. ": Aurora refused the change\n";
			else
				changed = changed + 1;
			end
		end
	end

	-- Read them again: what the list says now, not what was asked for.
	local text = "The covers now start:\n\n" .. summary();
	if problems ~= "" then
		text = text .. "\nNot changed:\n" .. problems;
	end
	if changed == 0 then
		Script.ShowMessageBox("Toy Portal covers", text, "OK");
		return;
	end
	ret = Script.ShowMessageBox("Toy Portal covers", text .. "\nAurora has to reload for this to work.", "Reload now", "Later");
	if ret.Button == 1 then
		Aurora.Restart();
	end
end
