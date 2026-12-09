// Puts the AI Command Center icon into Chromium, so the browser window, its taskbar button and the
// program file show it instead of Chromium's. Two places hold Chromium's icon:
//   chrome.dll  icon group #101: what the browser window (and so the taskbar) shows
//   chrome.exe  icon group IDR_MAINFRAME: what Explorer shows for the program file
// It replaces that group's images with the ones from an .ico file, using the Windows
// resource-update API. Run as:  "AI Command Center Browser.exe" --apply-icon <chrome.dll|chrome.exe> <icon.ico>
// The browser must be closed (Windows can't change a file that's in use).
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;

static class IconPatch
{
    const int RT_ICON = 3;
    const int RT_GROUP_ICON = 14;
    const uint LOAD_LIBRARY_AS_DATAFILE = 0x2;
    const uint LOAD_LIBRARY_AS_IMAGE_RESOURCE = 0x20;

    delegate bool EnumResNameProc(IntPtr module, IntPtr type, IntPtr name, IntPtr param);
    delegate bool EnumResLangProc(IntPtr module, IntPtr type, IntPtr name, ushort lang, IntPtr param);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern IntPtr LoadLibraryEx(string file, IntPtr reserved, uint flags);
    [DllImport("kernel32.dll")] static extern bool FreeLibrary(IntPtr module);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool EnumResourceNames(IntPtr module, IntPtr type, EnumResNameProc cb, IntPtr param);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool EnumResourceLanguages(IntPtr module, IntPtr type, IntPtr name, EnumResLangProc cb, IntPtr param);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern IntPtr BeginUpdateResource(string file, bool deleteExisting);
    // The wide (W) version: text names like IDR_MAINFRAME are passed as UTF-16.
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode, EntryPoint = "UpdateResourceW")] static extern bool UpdateResource(IntPtr update, IntPtr type, IntPtr name, ushort lang, byte[] data, uint size);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool EndUpdateResource(IntPtr update, bool discard);

    static bool IsIntResource(IntPtr p) { return ((ulong)p.ToInt64() >> 16) == 0; }

    public static int Apply(string exe, string ico)
    {
        // 1. Find the main icon group, its language, and the highest icon id in use.
        IntPtr module = LoadLibraryEx(exe, IntPtr.Zero, LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE);
        if (module == IntPtr.Zero) throw new IOException("Can't open " + exe + " (error " + Marshal.GetLastWin32Error() + ").");
        // Icon groups are named by number or by text (Chromium uses text such as IDR_MAINFRAME).
        int groupId = -1;
        string groupName = null;
        var names = new List<string>();
        ushort lang = 0;
        int maxIcon = 0;
        try
        {
            EnumResourceNames(module, (IntPtr)RT_GROUP_ICON, (m, t, n, p) =>
            {
                if (IsIntResource(n)) { int id = (int)n.ToInt64(); if (groupId < 0 || id < groupId) groupId = id; names.Add("#" + id); }
                else names.Add(Marshal.PtrToStringUni(n));
                return true;
            }, IntPtr.Zero);
            if (groupId < 0)
            {
                groupName = names.Contains("IDR_MAINFRAME") ? "IDR_MAINFRAME" : (names.Count > 0 ? names[0] : null);
                if (groupName == null) throw new InvalidDataException("No icon group in " + exe + ".");
            }
            bool gotLang = false;
            IntPtr nameArg = groupName == null ? (IntPtr)groupId : Marshal.StringToHGlobalUni(groupName);
            try
            {
                EnumResourceLanguages(module, (IntPtr)RT_GROUP_ICON, nameArg, (m, t, n, l, p) =>
                {
                    if (!gotLang) { lang = l; gotLang = true; }
                    return true;
                }, IntPtr.Zero);
            }
            finally { if (groupName != null) Marshal.FreeHGlobal(nameArg); }
            Console.Out.WriteLine("icon groups: " + string.Join(", ", names) + "; replacing " + (groupName ?? "#" + groupId) + " (language " + lang + ")");
            EnumResourceNames(module, (IntPtr)RT_ICON, (m, t, n, p) =>
            {
                if (IsIntResource(n)) maxIcon = Math.Max(maxIcon, (int)n.ToInt64());
                return true;
            }, IntPtr.Zero);
        }
        finally { FreeLibrary(module); }

        // 2. Read the .ico file: a directory of images.
        byte[] file = File.ReadAllBytes(ico);
        if (file.Length < 6 || BitConverter.ToUInt16(file, 2) != 1) throw new InvalidDataException(ico + " isn't an .ico file.");
        int count = BitConverter.ToUInt16(file, 4);
        var images = new List<byte[]>();
        var group_ = new MemoryStream();
        var w = new BinaryWriter(group_);
        w.Write((ushort)0); w.Write((ushort)1); w.Write((ushort)count);
        for (int i = 0; i < count; i++)
        {
            int e = 6 + 16 * i;
            int size = BitConverter.ToInt32(file, e + 8);
            int offset = BitConverter.ToInt32(file, e + 12);
            byte[] img = new byte[size];
            Buffer.BlockCopy(file, offset, img, 0, size);
            images.Add(img);
            // GRPICONDIRENTRY: the ICONDIRENTRY fields, with the resource id in place of the offset.
            w.Write(file, e, 12);
            w.Write((ushort)(maxIcon + 1 + i));
        }
        w.Flush();

        // 3. Write the new images and point the main group at them.
        IntPtr update = BeginUpdateResource(exe, false);
        if (update == IntPtr.Zero) throw new IOException("Can't update " + exe + " (error " + Marshal.GetLastWin32Error() + "). Is the browser still open?");
        bool ok = true;
        for (int i = 0; i < images.Count && ok; i++)
            ok = UpdateResource(update, (IntPtr)RT_ICON, (IntPtr)(maxIcon + 1 + i), lang, images[i], (uint)images[i].Length);
        byte[] grp = group_.ToArray();
        IntPtr groupArg = groupName == null ? (IntPtr)groupId : Marshal.StringToHGlobalUni(groupName);
        try { ok = ok && UpdateResource(update, (IntPtr)RT_GROUP_ICON, groupArg, lang, grp, (uint)grp.Length); }
        finally { if (groupName != null) Marshal.FreeHGlobal(groupArg); }
        if (!EndUpdateResource(update, !ok) || !ok) throw new IOException("Updating the icon in " + exe + " failed (error " + Marshal.GetLastWin32Error() + ").");
        return 0;
    }
}
