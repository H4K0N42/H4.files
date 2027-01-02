# Tells the viewer in Linux when a game has hidden the pointer. Games want to know how far the mouse was
# moved, but normally Windows only gets the position of the pointer.
if ((Get-CimInstance Win32_ComputerSystem).Manufacturer -ne 'QEMU') { exit }

Add-Type -Namespace WindowsVm -Name Mouse -UsingNamespace System.Threading -MemberDefinition @'
[StructLayout(LayoutKind.Sequential)]
struct CursorInfo { public int Size; public int Flags; public IntPtr Cursor; public int X; public int Y; }
[StructLayout(LayoutKind.Sequential)]
struct BitmapInfo {
    public int Size; public int Width; public int Height; public short Planes; public short Bits;
    public int Compression; public int ImageSize; public int XPerMeter; public int YPerMeter; public int Used; public int Important;
}
[DllImport("user32.dll")]
static extern bool GetCursorInfo(ref CursorInfo info);
[DllImport("user32.dll")]
static extern bool DrawIconEx(IntPtr dc, int x, int y, IntPtr icon, int width, int height, int step, IntPtr brush, int flags);
[DllImport("gdi32.dll")]
static extern IntPtr CreateCompatibleDC(IntPtr dc);
[DllImport("gdi32.dll")]
static extern IntPtr CreateDIBSection(IntPtr dc, ref BitmapInfo info, int usage, out IntPtr bits, IntPtr section, int offset);
[DllImport("gdi32.dll")]
static extern IntPtr SelectObject(IntPtr dc, IntPtr item);
[DllImport("gdi32.dll")]
static extern bool GdiFlush();
[DllImport("kernel32.dll")]
static extern int WTSGetActiveConsoleSessionId();
[DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
static extern IntPtr CreateFileW(string name, uint access, int share, IntPtr security, int creation, int flags, IntPtr template);
[DllImport("kernel32.dll")]
static extern bool WriteFile(IntPtr file, byte[] data, int size, out int written, IntPtr overlapped);
[DllImport("kernel32.dll")]
static extern bool CloseHandle(IntPtr handle);

const int Side = 128;
static IntPtr dc, bits;

// Old games like Minecraft 1.8 do not hide the pointer, but replace it with an empty picture.
static bool Empty(IntPtr cursor) {
    if (dc == IntPtr.Zero) {
        dc = CreateCompatibleDC(IntPtr.Zero);
        var info = new BitmapInfo { Size = 40, Width = Side, Height = Side, Planes = 1, Bits = 32 };
        SelectObject(dc, CreateDIBSection(dc, ref info, 0, out bits, IntPtr.Zero, 0));
    }
    var pixels = new int[Side * Side];
    foreach (int color in new[] { 0, 0xffffff }) {
        for (int i = 0; i < pixels.Length; i++) pixels[i] = color;
        Marshal.Copy(pixels, 0, bits, pixels.Length);
        if (!DrawIconEx(dc, 0, 0, cursor, 0, 0, 0, IntPtr.Zero, 3)) return false;
        GdiFlush();
        Marshal.Copy(bits, pixels, 0, pixels.Length);
        foreach (int pixel in pixels) if ((pixel & 0xffffff) != color) return false;
    }
    return true;
}

public static void Run(int session) {
    var invalid = new IntPtr(-1);
    IntPtr port = invalid, last = IntPtr.Zero;
    bool empty = false;
    byte sent = 0;
    int age = 0;
    while (true) {
        if (WTSGetActiveConsoleSessionId() != session) {
            if (port != invalid) { CloseHandle(port); port = invalid; }
            Thread.Sleep(1000);
            continue;
        }
        if (port == invalid) {
            port = CreateFileW(@"\\.\Global\org.windows-vm.mouse", 0x40000000, 0, IntPtr.Zero, 3, 0, IntPtr.Zero);
            if (port == invalid) { Thread.Sleep(1000); continue; }
            sent = 0;
        }
        var info = new CursorInfo { Size = Marshal.SizeOf(typeof(CursorInfo)) };
        bool hidden = false;
        if (GetCursorInfo(ref info)) {
            if (info.Cursor != last) {
                last = info.Cursor;
                empty = last != IntPtr.Zero && Empty(last);
            }
            hidden = info.Flags == 0 || (info.Flags == 1 && empty);
        }
        byte state = (byte)(hidden ? '1' : '0');
        // A viewer that was opened later has missed the last change.
        if (state != sent || ++age >= 30) {
            int written;
            if (!WriteFile(port, new[] { state }, 1, out written, IntPtr.Zero)) { CloseHandle(port); port = invalid; }
            sent = state;
            age = 0;
        }
        Thread.Sleep(15);
    }
}
'@
[WindowsVm.Mouse]::Run([Diagnostics.Process]::GetCurrentProcess().SessionId)
