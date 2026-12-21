// buldozer script channel, protocol 1.
//
// Python writes buldozer_req_<n>.txt into the viewer's profile folder; once per frame this script
// checks for the one request it expects next, applies it, writes buldozer_res_<n>.txt, deletes the
// request and rewrites buldozer_ready.txt.  Unasked reports go to buldozer_evt_<m>.txt.
// Layout of every file: "buldozer 1", "id <n>", ..., "end".  See docs/buldozer.md of the buldozer package.
//
// Never call Camera.GetCurrentCamera(); Camera.GetCurrentFOV() only while this script's own
// camera is active (both crash the viewer otherwise).

class BuldozerChannel
{
	static const int PROTOCOL = 1;
	static const int MAX_PER_FRAME = 8;
	static const int MAX_LINES = 64;

	static ref BuldozerChannel s_Instance;

	int m_Next;
	int m_Frame;
	int m_Event;
	int m_Handled;
	float m_Fov;
	bool m_HadCam;
	Camera m_Cam;              // the engine clears this reference when the camera goes away

	void BuldozerChannel()
	{
		m_Next = 1;
		m_Frame = 0;
		m_Event = 0;
		m_Handled = 0;
		m_Fov = -1;
		m_HadCam = false;
		WriteReady();
	}

	static void Tick()
	{
		if (!s_Instance)
			s_Instance = new BuldozerChannel();
		s_Instance.Update();
	}

	// ---- per frame ----------------------------------------------------------------------
	void Update()
	{
		m_Frame++;
		if (m_HadCam && !m_Cam)
		{
			m_HadCam = false;
			TStringArray ev = new TStringArray;
			ev.Insert("note the script camera was removed (another model shown?)");
			WriteEvent("camera_lost", ev);
		}
		for (int i = 0; i < MAX_PER_FRAME; i++)
		{
			string req = FileName("req", m_Next);
			if (!FileExist(req))
				return;
			if (!Handle(req))
				return;
		}
	}

	// ---- names and numbers --------------------------------------------------------------
	static string FileName(string kind, int n)
	{
		return "$profile:buldozer_" + kind + "_" + n.ToStringLen(8) + ".txt";
	}

	// fixed-point text with five decimals (float.ToString drops digits on large coordinates)
	static string Num(float v)
	{
		string sign = "";
		if (v < 0)
		{
			sign = "-";
			v = -v;
		}
		int ip = Math.Floor(v);
		int fp = Math.Round((v - ip) * 100000);
		if (fp >= 100000)
		{
			ip = ip + 1;
			fp = fp - 100000;
		}
		return sign + ip.ToString() + "." + fp.ToStringLen(5);
	}

	static string Vec(vector v)
	{
		return Num(v[0]) + " " + Num(v[1]) + " " + Num(v[2]);
	}

	static bool ParseVec(string text, out vector v)
	{
		TStringArray parts = new TStringArray;
		text.Split(" ", parts);
		TStringArray nums = new TStringArray;
		for (int i = 0; i < parts.Count(); i++)
		{
			if (parts.Get(i) != "")
				nums.Insert(parts.Get(i));
		}
		if (nums.Count() != 3)
			return false;
		v = Vector(nums.Get(0).ToFloat(), nums.Get(1).ToFloat(), nums.Get(2).ToFloat());
		return true;
	}

	// ---- files --------------------------------------------------------------------------
	void WriteFile(string name, int id, string verb, TStringArray body)
	{
		FileHandle f = OpenFile(name, FileMode.WRITE);
		if (f == 0)
			return;
		FPrintln(f, "buldozer 1");
		FPrintln(f, "id " + id.ToString());
		if (verb != "")
			FPrintln(f, "verb " + verb);
		for (int i = 0; i < body.Count(); i++)
			FPrintln(f, body.Get(i));
		FPrintln(f, "end");
		CloseFile(f);
	}

	void WriteReady()
	{
		TStringArray body = new TStringArray;
		body.Insert("next " + m_Next.ToString());
		body.Insert("frame " + m_Frame.ToString());
		body.Insert("handled " + m_Handled.ToString());
		WriteFile("$profile:buldozer_ready.txt", 0, "", body);
	}

	void WriteEvent(string name, TStringArray extra)
	{
		m_Event++;
		TStringArray body = new TStringArray;
		body.Insert("status ok");
		body.Insert("frame " + m_Frame.ToString());
		for (int i = 0; i < extra.Count(); i++)
			body.Insert(extra.Get(i));
		WriteFile(FileName("evt", m_Event), m_Event, "event." + name, body);
	}

	// ---- one request --------------------------------------------------------------------
	bool Handle(string req)
	{
		FileHandle f = OpenFile(req, FileMode.READ);
		if (f == 0)
			return false;                       // not readable yet: try again next frame
		TStringArray lines = new TStringArray;
		string line;
		int guard = 0;
		while (guard < MAX_LINES * 2 && FGets(f, line) >= 0)
		{
			guard++;
			line = line.Trim();
			if (line != "")
				lines.Insert(line);
		}
		CloseFile(f);

		TStringArray res = new TStringArray;
		string verb = "";
		string err = "";
		ref map<string, string> args = new map<string, string>;
		int n = lines.Count();
		if (n < 3 || lines.Get(0) != "buldozer 1" || lines.Get(n - 1) != "end")
		{
			err = "malformed";
		}
		else
		{
			for (int i = 1; i < n - 1; i++)
			{
				string l = lines.Get(i);
				string key = l;
				string value = "";
				int sp = l.IndexOf(" ");
				if (sp >= 0)
				{
					key = l.Substring(0, sp);
					value = l.Substring(sp + 1, l.Length() - sp - 1).Trim();
				}
				if (key == "verb")
					verb = value;
				else
					args.Set(key, value);
			}
			if (args.Contains("id") && args.Get("id").ToInt() != m_Next)
				err = "id " + args.Get("id") + " in file " + m_Next.ToString();
			else if (verb == "")
				err = "malformed: no verb";
			else
				err = Apply(verb, args, res);
		}

		TStringArray body = new TStringArray;
		if (err == "")
		{
			body.Insert("status ok");
		}
		else
		{
			body.Insert("status error");
			body.Insert("error " + err);
		}
		for (int j = 0; j < res.Count(); j++)
			body.Insert(res.Get(j));
		// the ready file goes first: once Python sees the response, the ready file already names the
		// next request, so a second channel reading it never reuses a number
		int done = m_Next;
		DeleteFile(req);
		m_Next++;
		m_Handled++;
		WriteReady();
		WriteFile(FileName("res", done), done, verb, body);
		return true;
	}

	// returns "" on success, else the error text
	string Apply(string verb, map<string, string> args, TStringArray res)
	{
		if (verb == "ping")
		{
			string world = "";
			GetGame().GetWorldName(world);
			res.Insert("frame " + m_Frame.ToString());
			res.Insert("time " + Num(GetGame().GetTickTime()));
			res.Insert("world " + world);
			return "";
		}
		if (verb == "view.set")
			return ViewSet(args, res);
		if (verb == "view.get")
		{
			ReportView(res, true);
			return "";
		}
		if (verb == "view.release")
		{
			if (m_Cam)
				m_Cam.SetActive(false);
			res.Insert("note the view stays where the script camera was; it does not return to the editor camera");
			ReportView(res, false);
			return "";
		}
		if (verb == "env.date")
		{
			if (!args.Contains("date"))
				return "missing date";
			TStringArray d = new TStringArray;
			args.Get("date").Split(" ", d);
			if (d.Count() != 5)
				return "date needs y m d h min";
			GetGame().GetWorld().SetDate(d.Get(0).ToInt(), d.Get(1).ToInt(), d.Get(2).ToInt(), d.Get(3).ToInt(), d.Get(4).ToInt());
			res.Insert("date " + args.Get("date"));
			return "";
		}
		return "unknown verb " + verb;
	}

	string ViewSet(map<string, string> args, TStringArray res)
	{
		vector pos;
		vector ori;
		if (!args.Contains("pos") || !ParseVec(args.Get("pos"), pos))
			return "pos x y z needed";
		if (!args.Contains("ori") || !ParseVec(args.Get("ori"), ori))
			return "ori yaw pitch roll needed";
		if (!m_Cam)
		{
			m_Cam = Camera.Cast(GetGame().CreateObject("staticcamera", pos, true));
			if (!m_Cam)
				return "cannot create the camera";
		}
		m_Cam.SetActive(true);
		m_Cam.SetPosition(pos);
		m_Cam.SetOrientation(ori);
		if (args.Contains("fov"))
		{
			m_Fov = args.Get("fov").ToFloat();
			m_Cam.SetFOV(m_Fov);
		}
		m_HadCam = true;
		ReportView(res, false);
		return "";
	}

	// readFov: ask the engine for the field of view (only ever while our own camera is active)
	void ReportView(TStringArray res, bool readFov)
	{
		vector pos;
		vector dir;
		vector ori;
		if (m_Cam && m_Cam.IsActive())
		{
			pos = m_Cam.GetPosition();
			dir = m_Cam.GetDirection();
			ori = m_Cam.GetOrientation();
			res.Insert("pos " + Vec(pos));
			res.Insert("dir " + Vec(dir));
			res.Insert("ori " + Vec(ori));
			if (readFov)
				res.Insert("fov " + Num(Camera.GetCurrentFOV()));
			else if (m_Fov >= 0)
				res.Insert("fov " + Num(m_Fov));
			res.Insert("owner script");
			return;
		}
		pos = GetGame().GetCurrentCameraPosition();
		dir = GetGame().GetCurrentCameraDirection();
		float yaw = Math.Atan2(dir[0], dir[2]) * Math.RAD2DEG;
		float pitch = Math.Asin(Math.Clamp(dir[1], -1, 1)) * Math.RAD2DEG;
		res.Insert("pos " + Vec(pos));
		res.Insert("dir " + Vec(dir));
		res.Insert("ori " + Num(yaw) + " " + Num(pitch) + " " + Num(0));
		res.Insert("owner editor");
	}
}

modded class MissionBase
{
	override void OnUpdate(float timeslice)
	{
		super.OnUpdate(timeslice);
		BuldozerChannel.Tick();
	}
}
