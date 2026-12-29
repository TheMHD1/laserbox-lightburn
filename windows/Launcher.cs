// Desktop entry point. The bridge, job converter and web dashboard are the
// same Python package on every OS. All launcher calls are local processes.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using System.Reflection;
using Data = System.Collections.Generic.Dictionary<string, object>;

[assembly: AssemblyTitle("Laserbox for LightBurn")]
[assembly: AssemblyProduct("Laserbox for LightBurn")]
[assembly: AssemblyVersion("1.0.0.2")]
[assembly: AssemblyInformationalVersion("1.0.0-alpha.2")]

class Launcher : Form {
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Python = Path.Combine(Root, "runtime", "python.exe");
    const string Bridge = "-I -B -X utf8 -m laserbox ";
    const string Desktop = "-I -B -X utf8 -m laserbox.desktop ";
    static readonly Color Teal = Color.FromArgb(15,78,69);
    static readonly Color Ink = Color.FromArgb(22,49,46);
    static readonly Color Quiet = Color.FromArgb(66,92,87);
    static readonly Color Paper = Color.FromArgb(246,248,245);

    Label status, detail, footer;
    Button open, pair, close, demo;
    TextBox ip;
    Panel body;
    Process demonstration;
    bool busy;

    static ProcessStartInfo Command(string args) {
        var info = new ProcessStartInfo(Python, args);
        info.WorkingDirectory = Root;
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        // An existing development shell must not mix demo and hardware settings.
        info.EnvironmentVariables.Remove("LASERBOX_SIMULATOR");
        info.EnvironmentVariables.Remove("LASERBOX_PORTS");
        return info;
    }

    static Data Call(string action, Data data) {
        var codec = new JavaScriptSerializer();
        var options = Command(Desktop + action);
        options.RedirectStandardInput = options.RedirectStandardOutput = true;
        options.StandardOutputEncoding = new UTF8Encoding(false);
        using (var child = Process.Start(options)) {
            byte[] bytes = Encoding.UTF8.GetBytes(codec.Serialize(data ?? new Data()) + "\n");
            child.StandardInput.BaseStream.Write(bytes, 0, bytes.Length);
            child.StandardInput.Close();
            var output = child.StandardOutput.ReadToEndAsync();
            if (!child.WaitForExit(40000))
                throw new Exception("The helper has not replied. Check the bridge status before trying again.");
            var response = codec.Deserialize<Data>(output.GetAwaiter().GetResult());
            if (response == null) throw new Exception("No reply from the local helper. Check the installation.");
            if (response.ContainsKey("error")) throw new Exception((string)response["error"]);
            if (child.ExitCode != 0) throw new Exception("The local helper reported an error.");
            return response;
        }
    }

    static Task<Data> Ask(string action, Data data = null) {
        return Task.Run(() => Call(action, data));
    }

    static void ShowFile(string path) {
        Process.Start(new ProcessStartInfo(path) {UseShellExecute = true});
    }

    static void ShowLocal(Data reply, bool simulation) {
        string expected = simulation ? "http://127.0.0.1:21004" : "http://127.0.0.1:20004";
        if ((string)reply["url"] != expected) throw new Exception("Unexpected dashboard address.");
        ShowFile(expected + "/");
    }

    Label TextAt(Control parent, string message, int x, int y, int w, int h, float size,
                 Color color, bool bold = false) {
        Label field = new Label {Text = message, AutoSize = false, ForeColor = color,
            Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular),
            BackColor = Color.Transparent, TextAlign = ContentAlignment.MiddleLeft,
            Location = new Point(x,y), Size = new Size(w,h), UseMnemonic = false};
        parent.Controls.Add(field);
        return field;
    }

    Button ActionAt(string title, int x, int y, int w, Func<Task> fn, bool primary = false) {
        var button = new Button {Text = title, Size = new Size(w,40), Location = new Point(x,y),
            Font = new Font("Segoe UI", 10, FontStyle.Bold), FlatStyle = FlatStyle.Flat,
            Cursor = Cursors.Hand, BackColor = primary ? Teal : Color.White,
            ForeColor = primary ? Color.White : Teal, UseMnemonic = false};
        button.FlatAppearance.BorderColor = primary ? Teal : Color.FromArgb(180,203,195);
        button.Click += async delegate { await Do(fn); };
        body.Controls.Add(button);
        return button;
    }

    async Task Do(Func<Task> fn) {
        if (busy) return;
        busy = true;
        body.Enabled = false;
        UseWaitCursor = true;
        try { await fn(); }
        catch (Exception ex) {
            footer.Text = "Check the message and try again.";
            MessageBox.Show(this, ex.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally { UseWaitCursor = false; body.Enabled = true; busy = false; }
    }

    async Task State() {
        Data s = await Ask("state");
        bool bound = (bool)s["bound"], active = (bool)s["active"];
        status.Text = active ? "Bridge running" : bound ? "Laserbox paired" : "Connect a Laserbox";
        detail.Text = (bound ? s["model"] + "   /   " : "") + s["message"];
        open.Text = active ? "Open dashboard" : "Start bridge";
        open.Enabled = bound || active;
        close.Enabled = active;
        pair.Enabled = ip.Enabled = !active;
        if (demonstration != null && demonstration.HasExited) {
            demonstration.Dispose();
            demonstration = null;
        }
        demo.Text = demonstration == null ? "Try simulator" : "Close simulator";
        footer.Text = "Version " + s["version"] + "     |     Live jobs require supervision at the machine.";
    }

    async Task Pair() {
        var data = new Data {{"ip",ip.Text.Trim()}};
        footer.Text = "Reading machine identity. No job is sent.";
        var machine = await Ask("find", data);
        if (MessageBox.Show(this, "Found " + machine["variant"] + " via " + machine["link"] +
            ".\n\nPair this Laserbox and read its camera calibration? No job will be sent.",
            "Confirm machine", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
            MessageBoxDefaultButton.Button2) != DialogResult.Yes) { await State(); return; }
        data["identity"] = machine["identity"];
        var reply = await Ask("pair", data);
        await State();
        MessageBox.Show(this, "Paired. In LightBurn choose Devices, then Import, and select Laserbox-LIVE.lbdev. " +
            "Use Absolute Coords.\n\n" + reply["message"], Text, MessageBoxButtons.OK, MessageBoxIcon.Information);
        ShowFile((string)reply["folder"]);
    }

    async Task Dashboard() {
        var s = await Ask("state");
        if (!(bool)s["bound"]) throw new Exception("Pair a Laserbox first.");
        footer.Text = "Starting the local bridge…";
        using (var child = Process.Start(Command(Bridge + "run --background"))) {
            var reply = await Ask("ready");
            await State();
            if (!close.Enabled) throw new Exception("The bridge did not start. Open Diagnostics.");
            ShowLocal(reply,false);
        }
    }

    async Task End() {
        if (MessageBox.Show(this,"Close the idle bridge? This does not stop a machine job.",
            "Close bridge",MessageBoxButtons.YesNo,MessageBoxIcon.Question,
            MessageBoxDefaultButton.Button2)==DialogResult.Yes) await Ask("close");
        await State();
    }

    async Task Demo() {
        if (demonstration != null && !demonstration.HasExited) {
            demonstration.StandardInput.Close();
            bool ended = await Task.Run(() => demonstration.WaitForExit(18000));
            if (!ended) throw new Exception("The demo is still closing. Wait and refresh.");
        } else {
            var args = Command(Desktop + "demo");
            args.RedirectStandardInput = true;
            demonstration = Process.Start(args);
            var reply = await Ask("demo-ready");
            if (demonstration.HasExited) throw new Exception("The demo could not start. Check ports 21003–21006.");
            ShowLocal(reply,true);
        }
        await State();
    }

    Launcher() {
        AutoScaleDimensions = new SizeF(96,96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(654,565);
        Text = "Laserbox for LightBurn";
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        BackColor = Paper;
        Font = new Font("Segoe UI",10);
        Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        var header = new Panel {BackColor=Teal, Location=new Point(0,0),Size=new Size(654,90)};
        Controls.Add(header);
        TextAt(header,"Laserbox for LightBurn",25,8,550,46,21,Color.White,true);
        TextAt(header,"MAKEBLOCK    /    ORIGINAL LASERBOX    /    USB + NETWORK",28,51,590,25,9,
               Color.FromArgb(201,232,211),true);
        body = new Panel {Location=new Point(0,90),Size=new Size(654,410)};
        Controls.Add(body);
        status = TextAt(body,"Checking the bridge…",26,13,460,33,15,Ink,true);
        detail = TextAt(body,"",27,47,591,33,10,Quiet);
        ActionAt("Refresh",516,18,112,State);
        TextAt(body,"USB or saved connection by default. For Ethernet or Wi-Fi, enter the machine IP.",
               27,84,604,29,10,Ink);
        ip = new TextBox {AccessibleName="Optional Laserbox network address",MaxLength=15,Location=new Point(28,121),
                          Size=new Size(187,32),Font=new Font("Segoe UI",12)};
        body.Controls.Add(ip);
        pair = ActionAt("Pair Laserbox",227,115,186,Pair);
        open = ActionAt("Start bridge",425,115,203,Dashboard,true);
        close = ActionAt("Close idle bridge",28,167,187,End);
        demo = ActionAt("Try simulator",227,167,186,Demo);
        ActionAt("Diagnostics",425,167,203,async delegate {
            var r=await Ask("diagnostics"); ShowFile((string)r["path"]);
        });
        TextAt(body,"LightBurn files",26,229,600,31,13,Ink,true);
        ActionAt("Device profiles",28,267,187,async delegate {ShowFile((string)(await Ask("files"))["folder"]);});
        ActionAt("Camera files",227,267,186,async delegate {ShowFile((string)(await Ask("camera"))["folder"]);});
        ActionAt("Test jobs",425,267,203,delegate { ShowFile(Path.Combine(Root,"examples"));return Task.FromResult(0);});
        TextAt(body,"Keep the enclosure closed. Stay with the machine during a job. Closing this window leaves the live bridge running.",
               27,317,596,46,10,Quiet);
        ActionAt("Windows guide",28,366,187,delegate {ShowFile(Path.Combine(Root,"Start Here.html"));return Task.FromResult(0);});
        ActionAt("Safety",227,366,186,delegate {ShowFile(Path.Combine(Root,"Safety.html"));return Task.FromResult(0);});
        ActionAt("App data",425,366,203,async delegate {ShowFile((string)(await Ask("support"))["folder"]);});
        footer = TextAt(this,"",28,506,598,46,9,Quiet);
        Shown += async delegate {await Do(State);};
        FormClosing += delegate(object sender, FormClosingEventArgs args) {
            if (busy) {args.Cancel=true;return;}
            if (demonstration != null && !demonstration.HasExited) demonstration.StandardInput.Close();
        };
    }

    [STAThread]
    public static int Main(string[] args) {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try {
            if (args.Length == 1 && args[0] == "--check") {
                using (var form = new Launcher()) {
                    form.CreateControl();
                    Data result = Call("state",null);
                    return form.open != null && result.ContainsKey("bound") ? 0 : 1;
                }
            }
            using (var gate = new System.Threading.Mutex(false, @"Local\LaserboxLightBurnDesktop")) {
                Application.Run(new Launcher());
            }
            return 0;
        } catch (Exception ex) {
            if(args.Length==0)MessageBox.Show(ex.Message,"Laserbox for LightBurn",MessageBoxButtons.OK,MessageBoxIcon.Error);
            return 1;
        }
    }
}
