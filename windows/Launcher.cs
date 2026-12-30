using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
internal static class Program
{
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
    private const uint JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800;
    private const int JobObjectExtendedLimitInformation = 9;
    [StructLayout(LayoutKind.Sequential)] private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    { public long PerProcessUserTimeLimit; public long PerJobUserTimeLimit; public uint LimitFlags; public UIntPtr MinimumWorkingSetSize; public UIntPtr MaximumWorkingSetSize; public uint ActiveProcessLimit; public UIntPtr Affinity; public uint PriorityClass; public uint SchedulingClass; }
    [StructLayout(LayoutKind.Sequential)] private struct IO_COUNTERS
    { public ulong ReadOperationCount; public ulong WriteOperationCount; public ulong OtherOperationCount; public ulong ReadTransferCount; public ulong WriteTransferCount; public ulong OtherTransferCount; }
    [StructLayout(LayoutKind.Sequential)] private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    { public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation; public IO_COUNTERS IoInfo; public UIntPtr ProcessMemoryLimit; public UIntPtr JobMemoryLimit; public UIntPtr PeakProcessMemoryUsed; public UIntPtr PeakJobMemoryUsed; }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION info, uint length);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool CloseHandle(IntPtr handle);
    private static string Quote(string value)
    {
        if (value.Length > 0 && value.IndexOfAny(new char[] { ' ', '\t', '"' }) < 0) return value;
        StringBuilder result = new StringBuilder(); result.Append('"'); int slashes = 0;
        foreach (char ch in value)
        {
            if (ch == '\\') { slashes++; continue; }
            if (ch == '"') { result.Append('\\', slashes * 2 + 1); result.Append('"'); slashes = 0; continue; }
            if (slashes > 0) { result.Append('\\', slashes); slashes = 0; }
            result.Append(ch);
        }
        if (slashes > 0) result.Append('\\', slashes * 2); result.Append('"'); return result.ToString();
    }
    public static int Main(string[] args)
    {
        string directory = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        string pythonFile = Path.Combine(directory, "strata-bridge.python"); string scriptFile = Path.Combine(directory, "strata-bridge.py");
        if (!File.Exists(pythonFile) || !File.Exists(scriptFile)) { Console.Error.WriteLine("Bridge files missing. Re-run installer."); return 126; }
        string python = File.ReadAllText(pythonFile).Trim();
        if (!Path.IsPathRooted(python) || !File.Exists(python)) { Console.Error.WriteLine("Python not found: " + python); return 126; }
        ProcessStartInfo start = new ProcessStartInfo(); start.FileName = python;
        StringBuilder commandLine = new StringBuilder("-I ").Append(Quote(scriptFile));
        foreach (string arg in args) commandLine.Append(' ').Append(Quote(arg));
        start.Arguments = commandLine.ToString(); start.WorkingDirectory = directory; start.UseShellExecute = false; start.CreateNoWindow = true;
        start.RedirectStandardInput = true;
        start.EnvironmentVariables["STRATA_BRIDGE_START_GATE"] = "1";
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) { Console.Error.WriteLine("CreateJobObject failed: " + Marshal.GetLastWin32Error()); return 126; }
        try
        {
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
            if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, ref limits, (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION))))
            { Console.Error.WriteLine("SetInformationJobObject failed: " + Marshal.GetLastWin32Error()); return 126; }
            using (Process child = Process.Start(start))
            {
                if (child == null) return 126;
                if (!AssignProcessToJobObject(job, child.Handle))
                {
                    int error = Marshal.GetLastWin32Error();
                    try { child.StandardInput.Close(); child.Kill(); child.WaitForExit(); } catch { }
                    Console.Error.WriteLine("Could not attach Python to cleanup job (Win32 " + error + ").");
                    return 126;
                }
                // Do not let Python start the Strata child until it is inside this kill-on-close job.
                child.StandardInput.BaseStream.WriteByte(1);
                child.StandardInput.BaseStream.Flush();
                child.StandardInput.Close();
                child.WaitForExit(); return child.ExitCode;
            }
        }
        catch (Exception ex) { Console.Error.WriteLine("Launcher error: " + ex.Message); return 126; }
        finally { CloseHandle(job); }
    }
}