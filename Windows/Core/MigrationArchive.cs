using System;
using System.Buffers.Binary;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace AIToolkit.Windows;

internal static class MigrationArchive
{
    internal const int Chunk = 1024 * 1024;
    private const int ManifestLimit = 32 * 1024 * 1024;
    private static readonly byte[] Magic = Encoding.ASCII.GetBytes("AITWBACK1");
    internal sealed record Verified(MigrationManifest Manifest, string Identity);

    // Format v1: magic, salt (16), nonce prefix (8), then length-prefixed GCM
    // records. Each nonce is prefix || uint32-BE(sequence). The complete header
    // is authenticated for every record. Record 0 is the encrypted manifest;
    // subsequent 1 MiB records follow its file lengths, ending with a signed
    // empty record and EOF. No filename, digest or report counter is public.
    private sealed class Frames : IDisposable
    {
        private readonly AesGcm cipher;
        private readonly Stream stream;
        internal readonly byte[] Header;
        private readonly byte[] nonce = new byte[12];
        private uint sequence;

        internal Frames(Stream stream, string password, bool create)
        {
            this.stream = stream;
            if (password.Length == 0 || password.Length > 4096 || (create && password.Length < 8))
                throw new ArgumentException(create ? "备份密码需要 8 至 4096 个字符。" : "请输入原备份密码。");
            Header = new byte[Magic.Length + 24];
            if (create)
            {
                Magic.CopyTo(Header, 0);
                RandomNumberGenerator.Fill(Header.AsSpan(Magic.Length));
                stream.Write(Header);
            }
            else
            {
                stream.ReadExactly(Header);
                if (!Header.AsSpan(0, Magic.Length).SequenceEqual(Magic))
                    throw new InvalidDataException("文件不是受支持的 Windows 加密备份。");
            }
            var key = Rfc2898DeriveBytes.Pbkdf2(password, Header.AsSpan(Magic.Length, 16), 600000, HashAlgorithmName.SHA256, 32);
            try { cipher = new AesGcm(key, 16); }
            finally { CryptographicOperations.ZeroMemory(key); }
            Header.AsSpan(Magic.Length + 16, 8).CopyTo(nonce);
        }

        private void Advance()
        {
            if (sequence == uint.MaxValue) throw new InvalidDataException("备份超过此格式的最大记录数。");
            BinaryPrimitives.WriteUInt32BigEndian(nonce.AsSpan(8), sequence++);
        }

        internal void Write(ReadOnlySpan<byte> plain, Span<byte> encrypted)
        {
            Advance();
            Span<byte> tag = stackalloc byte[16], length = stackalloc byte[4];
            BinaryPrimitives.WriteInt32LittleEndian(length, plain.Length);
            cipher.Encrypt(nonce, plain, encrypted[..plain.Length], tag, Header);
            stream.Write(length);
            stream.Write(encrypted[..plain.Length]);
            stream.Write(tag);
        }

        private int Length()
        {
            Span<byte> raw = stackalloc byte[4];
            stream.ReadExactly(raw);
            return BinaryPrimitives.ReadInt32LittleEndian(raw);
        }

        internal byte[] Manifest()
        {
            int n = Length();
            if (n <= 0 || n > ManifestLimit) throw new InvalidDataException("备份清单大小无效。");
            var plain = new byte[n];
            ReadBody(plain, new byte[n]);
            return plain;
        }

        private void ReadBody(Span<byte> plain, Span<byte> encrypted)
        {
            Advance();
            stream.ReadExactly(encrypted);
            Span<byte> tag = stackalloc byte[16];
            stream.ReadExactly(tag);
            try { cipher.Decrypt(nonce, encrypted, tag, plain, Header); }
            catch (CryptographicException e) { throw new InvalidDataException("备份密码错误，或文件未通过完整性核验。", e); }
        }

        internal void Read(Span<byte> plain, Span<byte> encrypted)
        {
            if (Length() != plain.Length) throw new InvalidDataException("备份分块长度无效。");
            ReadBody(plain, encrypted[..plain.Length]);
        }

        public void Dispose() => cipher.Dispose();
    }

    internal static void Create(string home, string destination, string password, MigrationManifest manifest)
    {
        var raw = JsonSerializer.SerializeToUtf8Bytes(manifest);
        if (raw.Length > ManifestLimit) throw new IOException("备份清单太大。");
        using var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        using var frames = new Frames(output, password, true);
        frames.Write(raw, new byte[raw.Length]);
        var plain = new byte[Chunk];
        var encrypted = new byte[Chunk];
        try
        {
            foreach (var file in manifest.Files)
            {
                string path = MigrationFiles.Local(home, file.Path);
                using var input = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
                using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                long remaining = file.Size;
                while (remaining > 0)
                {
                    int n = (int)Math.Min(Chunk, remaining);
                    input.ReadExactly(plain.AsSpan(0, n));
                    hash.AppendData(plain, 0, n);
                    frames.Write(plain.AsSpan(0, n), encrypted);
                    remaining -= n;
                }
                if (input.ReadByte() != -1 || Convert.ToHexString(hash.GetHashAndReset()) != file.Hash)
                    throw new IOException("源文件在备份过程中发生了变化，请退出应用并重试。");
            }
            frames.Write(ReadOnlySpan<byte>.Empty, encrypted);
            output.Flush(true);
        }
        finally { CryptographicOperations.ZeroMemory(plain); }
    }

    internal static Verified Read(string source, string password, Action<Verified>? start = null,
        Func<int, FileStream>? stage = null)
    {
        MigrationFiles.SafePath(source);
        using var input = new FileStream(source, FileMode.Open, FileAccess.Read, FileShare.Read);
        using var frames = new Frames(input, password, false);
        var raw = frames.Manifest();
        var manifest = JsonSerializer.Deserialize<MigrationManifest>(raw);
        if (manifest?.Version != 1 || manifest.Files == null || manifest.Files.Count is 0 or > 100000)
            throw new InvalidDataException("不支持此备份清单。");
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        long total = 0;
        foreach (var file in manifest.Files)
        {
            if (file == null || file.Path == null || file.Category == null || file.Hash == null ||
                MigrationFiles.Category(file.Path) != file.Category || !names.Add(file.Path) ||
                file.Size < 0 || file.Hash.Length != 64 || !file.Hash.All(Uri.IsHexDigit))
                throw new InvalidDataException("备份清单含不支持或重复的聊天文件。");
            total = checked(total + file.Size);
        }
        foreach (var name in names)
        {
            for (int cut = name.IndexOf('/'); cut >= 0; cut = name.IndexOf('/', cut + 1))
                if (names.Contains(name[..cut])) throw new InvalidDataException("备份清单的文件与目录位置发生冲突。");
        }
        if (total > input.Length - input.Position) throw new InvalidDataException("备份被截断。");
        using var identity = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        identity.AppendData(frames.Header);
        identity.AppendData(raw);
        var verified = new Verified(manifest, Convert.ToHexString(identity.GetHashAndReset()));
        start?.Invoke(verified);
        var plain = new byte[Chunk];
        var encrypted = new byte[Chunk];
        try
        {
            for (int i = 0; i < manifest.Files.Count; i++)
            {
                var file = manifest.Files[i];
                using var output = stage?.Invoke(i);
                using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                long remaining = file.Size;
                while (remaining > 0)
                {
                    int n = (int)Math.Min(Chunk, remaining);
                    frames.Read(plain.AsSpan(0, n), encrypted);
                    hash.AppendData(plain, 0, n);
                    output?.Write(plain, 0, n);
                    remaining -= n;
                }
                if (Convert.ToHexString(hash.GetHashAndReset()) != file.Hash)
                    throw new InvalidDataException("聊天文件的 SHA-256 核验失败。");
                output?.Flush(true);
            }
            frames.Read(Span<byte>.Empty, encrypted);
            if (input.ReadByte() != -1) throw new InvalidDataException("备份文件含未识别的尾部数据。");
            return verified;
        }
        finally { CryptographicOperations.ZeroMemory(plain); }
    }
}
