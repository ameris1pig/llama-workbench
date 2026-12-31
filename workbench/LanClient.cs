using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Windows.Forms;

class LanClient
{
    const string Server = "SERVER_ADDRESS";
    const string Fingerprint = "SERVER_FINGERPRINT";
    const int Port = SERVER_PORT;
    static string authority;
    static DateTime last = DateTime.UtcNow;

    static bool Verify(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors)
    {
        if (cert == null) return false;
        using (var leaf = new X509Certificate2(cert))
        using (var hash = SHA256.Create())
        {
            string digest = BitConverter.ToString(hash.ComputeHash(leaf.RawData)).Replace("-", "");
            return digest == Fingerprint && leaf.NotBefore <= DateTime.Now && leaf.NotAfter >= DateTime.Now;
        }
    }

    static SslStream Connect(TcpClient upstream)
    {
        var pending = upstream.BeginConnect(Server, Port, null, null);
        if (!pending.AsyncWaitHandle.WaitOne(6000)) throw new TimeoutException();
        upstream.EndConnect(pending);
        upstream.ReceiveTimeout = 60000;
        upstream.SendTimeout = 15000;
        var stream = new SslStream(upstream.GetStream(), false, Verify);
        stream.AuthenticateAsClient(Server, null, SslProtocols.Tls12, false);
        return stream;
    }

    static void Serve(TcpClient client)
    {
        using (client)
        try
        {
            client.ReceiveTimeout = 10000;
            var local = client.GetStream();
            var bytes = new MemoryStream();
            int lastFour = 0;
            while (lastFour != 0x0d0a0d0a)
            {
                int value = local.ReadByte();
                if (value < 0 || bytes.Length >= 32768) return;
                bytes.WriteByte((byte)value);
                lastFour = (lastFour << 8) | value;
            }
            string[] lines = Encoding.ASCII.GetString(bytes.ToArray()).Split(new[]{"\r\n"}, StringSplitOptions.None);
            string[] first = lines[0].Split(' ');
            if (first.Length != 3 || (first[0] != "GET" && first[0] != "POST") || !first[1].StartsWith("/")) return;
            bool host = false, sameOrigin = false;
            int length = 0;
            var request = new StringBuilder(first[0]+" "+first[1]+" HTTP/1.0\r\nHost: "+authority+"\r\n");
            foreach (string line in lines)
            {
                int index = line.IndexOf(':');
                if (index < 0) continue;
                string field = line.Substring(0,index).ToLowerInvariant();
                string value = line.Substring(index+1).Trim();
                if (field == "host") host = value == authority;
                if (field == "origin") sameOrigin = value == "http://"+authority;
                if (field == "content-length" && (!int.TryParse(value,out length) || length < 0 || length > 1048576)) return;
                if (field == "content-type" || field == "origin") request.AppendLine(line);
                if (field == "cookie")
                    foreach (string cookie in value.Split(';'))
                        if (cookie.Trim().StartsWith("wb_session=")) request.AppendLine("Cookie: "+cookie.Trim());
            }
            if (!host || (first[0] == "POST" && !sameOrigin)) return;
            last = DateTime.UtcNow;
            request.Append("Content-Length: "+length+"\r\nConnection: close\r\n\r\n");
            using (var upstream = new TcpClient())
            using (var remote = Connect(upstream))
            {
                byte[] header = Encoding.ASCII.GetBytes(request.ToString());
                remote.Write(header,0,header.Length);
                var buffer = new byte[16384];
                while (length > 0)
                {
                    int read = local.Read(buffer,0,Math.Min(length,buffer.Length));
                    if (read == 0) return;
                    remote.Write(buffer,0,read);
                    length -= read;
                }
                remote.CopyTo(local);
            }
        }
        catch (Exception) { }
    }

    [STAThread]
    static int Main(string[] args)
    {
        bool check = args.Length == 1 && args[0] == "--check";
        try
        {
            using (var upstream = new TcpClient())
            using (var stream = Connect(upstream))
            {
                byte[] probe = Encoding.ASCII.GetBytes("GET /api/health HTTP/1.0\r\nHost: "+Server+"\r\n\r\n");
                stream.Write(probe,0,probe.Length);
                if (!new StreamReader(stream).ReadLine().Contains(" 200 ")) throw new IOException();
            }
            if (check) return 0;
            var listener = new TcpListener(IPAddress.Loopback,0);
            listener.Start();
            authority = listener.LocalEndpoint.ToString();
            Process.Start("http://"+authority+"/");
            while ((DateTime.UtcNow-last).TotalMinutes < 5)
            {
                if (listener.Pending())
                {
                    var client = listener.AcceptTcpClient();
                    ThreadPool.QueueUserWorkItem(delegate { Serve(client); });
                }
                else Thread.Sleep(50);
            }
            listener.Stop();
            return 0;
        }
        catch (Exception)
        {
            if (!check) MessageBox.Show("无法连接工作台。请确认主机已启动，或请管理员更新桌面入口。","工作台");
            return 1;
        }
    }
}
