#Requires -Version 5.1
<#
User-run enrollment only. No API calls, files, environment secrets, or secret argv.
Generic credentials belong to the current Windows user. Not a defense against
other software running as that same user. Backend vault integration is separate.
#>
[CmdletBinding()]
param(
    [ValidateSet('all', 'deepseek', 'hy4', 'jev')]
    [string]$Role = 'all',
    [switch]$SelfTest
)

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Windows is required.' }

if (-not ('FinancialAgentCredentialSetupV1' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Security;

public static class FinancialAgentCredentialSetupV1 {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct Credential {
        public uint Flags, Type;
        public string TargetName, Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
        public uint CredentialBlobSize;
        public IntPtr CredentialBlob;
        public uint Persist, AttributeCount;
        public IntPtr Attributes;
        public string TargetAlias, UserName;
    }
    [DllImport("Advapi32.dll", EntryPoint="CredWriteW", CharSet=CharSet.Unicode,
        ExactSpelling=true, SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CredWrite(ref Credential credential, uint flags);
    [DllImport("Advapi32.dll", EntryPoint="CredReadW", CharSet=CharSet.Unicode,
        ExactSpelling=true, SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CredRead(string target, uint type, uint flags, out IntPtr result);
    [DllImport("Advapi32.dll", EntryPoint="CredDeleteW", CharSet=CharSet.Unicode,
        ExactSpelling=true, SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CredDelete(string target, uint type, uint flags);
    [DllImport("Advapi32.dll", ExactSpelling=true)]
    private static extern void CredFree(IntPtr pointer);

    public static bool Exists(string target) {
        IntPtr result;
        if (CredRead(target, 1, 0, out result)) {
            CredFree(result); // metadata check only: do not inspect the credential blob
            return true;
        }
        int error = Marshal.GetLastWin32Error();
        if (error == 1168) return false;
        throw new Win32Exception(error, "Credential presence check failed.");
    }

    public static void Save(string target, string userName, SecureString secret) {
        if (secret == null || secret.Length == 0 || secret.Length > 1280)
            throw new ArgumentException("Credential is blank or exceeds Windows size limits.");
        IntPtr blob = IntPtr.Zero;
        try {
            blob = Marshal.SecureStringToCoTaskMemUnicode(secret);
            Credential item = new Credential();
            item.Type = 1; // CRED_TYPE_GENERIC
            item.TargetName = target;
            item.UserName = userName;
            item.Comment = "Financial Agent local model credential";
            item.CredentialBlob = blob;
            item.CredentialBlobSize = checked((uint)(secret.Length * 2)); // UTF-16LE, excluding NUL
            item.Persist = 2; // CRED_PERSIST_LOCAL_MACHINE: this user across logons, not all users
            if (!CredWrite(ref item, 0))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Credential save failed.");
        } finally {
            if (blob != IntPtr.Zero) Marshal.ZeroFreeCoTaskMemUnicode(blob);
        }
    }

    public static void RunSelfTest() {
        // Never reads, writes, enumerates, or deletes the three production targets.
        string target = "FinancialAgent/SelfTest/" + Guid.NewGuid().ToString("N");
        string synthetic = "SYNTHETIC-vault-test-only-7f32";
        try {
            using (SecureString value = new SecureString()) {
                foreach (char c in synthetic) value.AppendChar(c);
                value.MakeReadOnly();
                Save(target, "synthetic-user", value);
            }
            if (!Exists(target)) throw new Exception("Synthetic credential was not saved.");
            IntPtr pointer;
            if (!CredRead(target, 1, 0, out pointer))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Synthetic read failed.");
            try {
                Credential item = (Credential)Marshal.PtrToStructure(pointer, typeof(Credential));
                if (item.UserName != "synthetic-user" || item.Persist != 2 ||
                    Marshal.PtrToStringUni(item.CredentialBlob, (int)item.CredentialBlobSize / 2) != synthetic)
                    throw new Exception("Synthetic credential round-trip mismatch.");
            } finally { CredFree(pointer); }
            using (SecureString blank = new SecureString()) {
                bool rejected = false;
                try { Save(target, "synthetic-user", blank); }
                catch (ArgumentException) { rejected = true; }
                if (!rejected) throw new Exception("Blank credential was accepted.");
            }
        } finally {
            if (Exists(target) && !CredDelete(target, 1, 0))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Synthetic cleanup failed.");
        }
        if (Exists(target)) throw new Exception("Synthetic credential was not removed.");
    }
}
'@
}

if ($SelfTest) {
    [FinancialAgentCredentialSetupV1]::RunSelfTest()
    Write-Host 'SELF_TEST_OK: synthetic write/read/blank-rejection/delete; no production keys accessed.'
    return
}

$items = @(
    @{ Role='deepseek'; Label='DeepSeek official'; Target='FinancialAgent/DeepSeek'; User='DEEPSEEK_API_KEY' },
    @{ Role='hy4'; Label='HY4 TokenHub'; Target='FinancialAgent/TokenHub'; User='FINRISK_TOKENHUB_API_KEY' },
    @{ Role='jev'; Label='Jev TypeSafe'; Target='FinancialAgent/Jev'; User='TYPESAFE_API_KEY' }
)

Write-Host 'Save model API keys to Windows Credential Manager for the CURRENT Windows user.'
Write-Host 'Input is hidden. Empty input skips a model. No model API requests will be made.'
$saved = 0
foreach ($item in $items) {
    if ($Role -ne 'all' -and $item.Role -ne $Role) { continue }
    if ([FinancialAgentCredentialSetupV1]::Exists($item.Target)) {
        $answer = Read-Host ($item.Label + ' already exists. Replace it? [y/N]')
        if ($answer -notin @('y', 'Y')) {
            Write-Host ('SKIPPED: ' + $item.Target + ' (existing credential preserved)')
            continue
        }
    }
    $secure = $null
    try {
        $secure = Read-Host ($item.Label + ' API key (hidden; Enter to skip)') -AsSecureString
        if ($secure.Length -eq 0) {
            Write-Host ('SKIPPED: ' + $item.Target)
            continue
        }
        [FinancialAgentCredentialSetupV1]::Save($item.Target, $item.User, $secure)
        if (-not [FinancialAgentCredentialSetupV1]::Exists($item.Target)) {
            throw 'Credential save could not be confirmed.'
        }
        $saved++
        Write-Host ('SAVED: ' + $item.Target + ' (key not displayed)')
    } finally {
        if ($null -ne $secure) { $secure.Dispose(); $secure = $null }
    }
}
Write-Host ('Finished. Credentials saved this run: ' + $saved + '. No model API calls made.')
Write-Host 'Tell the assistant only which model names were saved. Do not send any key.'
