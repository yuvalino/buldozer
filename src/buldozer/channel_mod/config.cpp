// buldozer script channel: loaded into the editor viewer with -mod=<this folder>.
// See docs/buldozer.md of the buldozer package, "Script channel".
class CfgPatches
{
	class buldozer_channel
	{
		units[] = {};
		weapons[] = {};
		requiredVersion = 0.1;
		requiredAddons[] = {"DZ_Data", "DZ_Scripts"};
	};
};

class CfgMods
{
	class buldozer_channel
	{
		dir = "buldozer_channel";
		name = "buldozer_channel";
		type = "mod";
		dependencies[] = {"Mission"};
		class defs
		{
			class missionScriptModule
			{
				value = "";
				files[] = {"buldozer_channel/scripts/5_Mission"};
			};
		};
	};
};
