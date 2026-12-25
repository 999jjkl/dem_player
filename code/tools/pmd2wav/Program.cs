// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 999jjkl
// pmd2wav — render a PMD .M / .M2 (PC-98 / PC-88) file to a 16-bit stereo WAV.
//
// PMDDotNETPlayer has a -D=WAVE option, but in the shipped build it never
// drives the driver: device 3 creates no wave writer and no render thread, so
// the program just waits for a console key (or dies on Console.KeyAvailable
// when stdin is redirected). This tool is the player's own EMU path — the same
// MDSound setup, the same chip writes — with the samples written to a WAV
// instead of DirectSound. It needs MDSound.dll, PMDDotNETDriver.dll,
// PMDDotNETCommon.dll and musicDriverInterface.dll beside it.
//
// Usage: pmd2wav.exe [-B=86|SPB|AUTO|...] [-L=n] <in.m> <out.wav>
//
// Part of dem_player (GPL-3.0-or-later). PMDDotNET is by KAJA / aosoft.

using System;
using System.Collections.Generic;
using System.IO;
using MDSound;
using musicDriverInterface;
using PMDDotNET.Common;
using PMDDotNET.Driver;

internal static class Program
{
    private const uint SamplingRate = 55467;   // the rate PMDDotNETPlayer uses
    private const uint SamplingBuffer = 1024;
    private const uint OpnaMasterClock = 7987200;
    private static readonly short[] EmuRenderBuf = new short[2];

    private static MDSound.MDSound mds;
    private static Driver drv;
    private static MDSound.PPZ8 ppz8;
    private static MDSound.PPSDRV ppsdrv;
    private static MDSound.P86 p86;

    private static bool isAUTO = true;
    private static bool isNRM;
    private static bool isSPB;
    private static bool isVA;
    private static bool usePPS;
    private static bool usePPZ;
    private static int loops = 1;
    private static string srcFile;

    private static int Main(string[] args)
    {
        System.Text.Encoding.RegisterProvider(System.Text.CodePagesEncodingProvider.Instance);

        string outFile = null;
        var pmdOptions = new List<string>();

        for (int i = 0; i < args.Length; i++)
        {
            string a = args[i];
            string up = a.ToUpperInvariant();
            if (up.StartsWith("-B=") || up.StartsWith("/B="))
            {
                SetBoard(up.Substring(3));
            }
            else if (up.StartsWith("-L=") || up.StartsWith("/L="))
            {
                if (!int.TryParse(up.Substring(3), out loops) || loops < 0) loops = 1;
            }
            else if (up == "-H" || up == "/?" || up.StartsWith("-VV=") || up.StartsWith("-VR=")
                     || up.StartsWith("-PPS=") || up.StartsWith("-PPZ="))
            {
                // accepted and ignored: the driver/emulator uses its own defaults
            }
            else if (srcFile == null)
            {
                srcFile = a;
            }
            else if (outFile == null)
            {
                outFile = a;
            }
            else
            {
                pmdOptions.Add(a);
            }
        }

        if (srcFile == null || !File.Exists(srcFile))
        {
            Console.Error.WriteLine("usage: pmd2wav.exe [-B=...] [-L=n] <in.m> <out.wav>");
            return 2;
        }
        if (outFile == null) outFile = Path.ChangeExtension(srcFile, ".wav");
        if (loops == 0) loops = 1;   // 0 means "forever" for the player; never end here

        try
        {
            return Render(srcFile, outFile, pmdOptions.ToArray());
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("pmd2wav: " + ex);
            return 1;
        }
    }

    private static int Render(string src, string dst, string[] pmdOptions)
    {
        string appDir = AppContext.BaseDirectory;
        string srcDir = Path.GetDirectoryName(Path.GetFullPath(src));

        var ym2608 = new MDSound.ym2608();
        var chip = new MDSound.MDSound.Chip
        {
            type = MDSound.MDSound.enmInstrumentType.YM2608,
            ID = 0,
            Instrument = ym2608,
            Update = ym2608.Update,
            Start = ym2608.Start,
            Stop = ym2608.Stop,
            Reset = ym2608.Reset,
            SamplingRate = SamplingRate,
            Clock = OpnaMasterClock,
            Volume = 0,
            Option = new object[] { appDir },
        };

        ppz8 = new MDSound.PPZ8();
        var chipPpz = new MDSound.MDSound.Chip
        {
            type = MDSound.MDSound.enmInstrumentType.PPZ8,
            ID = 0,
            Instrument = ppz8,
            Update = ppz8.Update,
            Start = ppz8.Start,
            Stop = ppz8.Stop,
            Reset = ppz8.Reset,
            SamplingRate = SamplingRate,
            Clock = OpnaMasterClock,
            Volume = 0,
            Option = null,
        };

        ppsdrv = new MDSound.PPSDRV();
        var chipPps = new MDSound.MDSound.Chip
        {
            type = MDSound.MDSound.enmInstrumentType.PPSDRV,
            ID = 0,
            Instrument = ppsdrv,
            Update = ppsdrv.Update,
            Start = ppsdrv.Start,
            Stop = ppsdrv.Stop,
            Reset = ppsdrv.Reset,
            SamplingRate = SamplingRate,
            Clock = OpnaMasterClock,
            Volume = 0,
            Option = null,
        };

        p86 = new MDSound.P86();
        var chip86 = new MDSound.MDSound.Chip
        {
            type = MDSound.MDSound.enmInstrumentType.mpcmX68k,
            ID = 0,
            Instrument = p86,
            Update = p86.Update,
            Start = p86.Start,
            Stop = p86.Stop,
            Reset = p86.Reset,
            SamplingRate = SamplingRate,
            Clock = OpnaMasterClock,
            Volume = 0,
            Option = null,
        };

        mds = new MDSound.MDSound(SamplingRate, SamplingBuffer,
            new MDSound.MDSound.Chip[] { chip, chipPpz, chipPps, chip86 });

        var dop = new PMDDotNETOption
        {
            isAUTO = isAUTO,
            isNRM = isNRM,
            isSPB = isSPB,
            isVA = isVA,
            usePPS = usePPS,
            usePPZ = usePPZ,
            isLoadADPCM = false,
            loadADPCMOnly = false,
            envPmd = new string[] { srcDir, appDir },
            srcFile = src,
            jumpIndex = -1,
        };

        drv = new Driver();
        drv.Init(src, OPNAWrite, OPNAWaitSend, dop, pmdOptions, null,
            PPZ8Write, PPSDRVWrite, P86Write);

        // AUTO rewrites the board flags while loading, so volume comes after.
        isNRM = dop.isNRM;
        isSPB = dop.isSPB;
        isVA = dop.isVA;
        usePPS = dop.usePPS;
        usePPZ = dop.usePPZ;

        int[] v = isNRM ? new[] { 12, -5, -191, -191 } : new[] { 0, -5, 0, 0 };
        mds.SetVolumeYM2608FM(v[0]);
        mds.SetVolumeYM2608PSG(v[1]);
        mds.SetVolumeYM2608Rhythm(v[2]);
        mds.SetVolumeYM2608Adpcm(v[3]);

        drv.StartRendering((int)SamplingRate,
            new Tuple<string, int>[] { new Tuple<string, int>("YM2608", (int)OpnaMasterClock) });
        drv.MusicSTART(0);

        long maxFrames = (long)SamplingRate * 60 * 30;   // 30 minute guard
        long frames = 0;
        int stopReason = 0;

        using (var fs = new FileStream(dst, FileMode.Create, FileAccess.Write, FileShare.Read))
        using (var bw = new BinaryWriter(fs))
        {
            WriteWaveHeader(bw, 0);

            while (true)
            {
                if (drv.GetStatus() <= 0) { stopReason = 1; break; }
                if (loops > 0 && drv.GetNowLoopCounter() > loops) { stopReason = 2; break; }
                if (frames >= maxFrames) { stopReason = 3; break; }

                mds.Update(EmuRenderBuf, 0, 2, OneFrame);
                bw.Write(EmuRenderBuf[0]);
                bw.Write(EmuRenderBuf[1]);
                frames++;
                if ((frames & 0x3FFFF) == 0) Console.Error.Write(".");
            }

            long dataBytes = frames * 4;
            bw.Flush();
            fs.Position = 0;
            WriteWaveHeader(bw, dataBytes);
            bw.Flush();
        }

        drv.MusicSTOP();
        drv.StopRendering();

        Console.Error.WriteLine();
        Console.Error.WriteLine($"pmd2wav: {frames} frames, " +
            $"{frames / (double)SamplingRate:F1}s, stop={stopReason}");
        return frames > 0 ? 0 : 3;
    }

    private static void WriteWaveHeader(BinaryWriter bw, long dataBytes)
    {
        bw.Write(new[] { (byte)'R', (byte)'I', (byte)'F', (byte)'F' });
        bw.Write((uint)(36 + dataBytes));
        bw.Write(new[] { (byte)'W', (byte)'A', (byte)'V', (byte)'E' });
        bw.Write(new[] { (byte)'f', (byte)'m', (byte)'t', (byte)' ' });
        bw.Write(16u);
        bw.Write((ushort)1);                 // PCM
        bw.Write((ushort)2);                 // stereo
        bw.Write(SamplingRate);
        bw.Write(SamplingRate * 4);          // byte rate
        bw.Write((ushort)4);                 // block align
        bw.Write((ushort)16);                // bits
        bw.Write(new[] { (byte)'d', (byte)'a', (byte)'t', (byte)'a' });
        bw.Write((uint)dataBytes);
    }

    private static void SetBoard(string v)
    {
        switch (v)
        {
            case "AUTO": isAUTO = true; return;
            case "NRM":
            case "OPN":
            case "2203":
            case "26": isAUTO = false; isNRM = true; isVA = false; isSPB = false; return;
            case "86":
            case "86B": isAUTO = false; isNRM = false; isVA = false; isSPB = false; return;
            case "SPB":
            case "OPNA":
            case "2608": isAUTO = false; isNRM = false; isVA = false; isSPB = true; return;
            case "VA_NRM": isAUTO = false; isNRM = true; isVA = true; isSPB = false; return;
            case "VA_86": isAUTO = false; isNRM = false; isVA = true; isSPB = false; return;
        }
    }

    private static void OneFrame()
    {
        drv.Rendering();
    }

    private static void OPNAWaitSend(long elapsed, int size)
    {
        // emulator only: there is no real chip that needs pacing
    }

    private static void OPNAWrite(ChipDatum dat)
    {
        if (dat == null) return;
        mds.WriteYM2608(0, (byte)dat.port, (byte)dat.address, (byte)dat.data);
    }

    private static int PPZ8Write(ChipDatum arg)
    {
        if (arg == null) return 0;
        if (arg.port == 0x03)
            return ppz8.LoadPcm(0, (byte)arg.address, (byte)arg.data, (byte[][])arg.addtionalData);
        return ppz8.Write(0, arg.port, arg.address, arg.data);
    }

    private static int PPSDRVWrite(ChipDatum arg)
    {
        if (arg == null) return 0;
        if (arg.port == 0x05)
            return ppsdrv.Load(0, (byte[])arg.addtionalData);
        return ppsdrv.Write(0, arg.port, arg.address, arg.data);
    }

    private static int P86Write(ChipDatum arg)
    {
        if (arg == null) return 0;
        if (arg.port == 0x00)
            return p86.LoadPcm(0, (byte)arg.address, (byte)arg.data, (byte[])arg.addtionalData);
        return p86.Write(0, arg.port, arg.address, arg.data);
    }
}
