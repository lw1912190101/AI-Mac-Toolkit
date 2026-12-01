namespace AIToolkit.Windows;

internal static class TestProgram
{
    [STAThread]
    static int Main(string[] args)
    {
        if (args is ["--ui-smoke"])
        {
            MainForm.RunSmokeTest();
            Console.WriteLine("WinForms smoke test passed");
            return 0;
        }
        var directory = Directory.CreateTempSubdirectory("ai-toolkit-tests-").FullName;
        try
        {
            StorageTests.Run(Directory.CreateDirectory(Path.Combine(directory, "storage")).FullName);
            Console.WriteLine("Storage tests passed");
            MigrationTests.Run(Directory.CreateDirectory(Path.Combine(directory, "migration")).FullName);
            Console.WriteLine("Migration tests passed");
            UpdateTests.Run().GetAwaiter().GetResult();
            Console.WriteLine("Windows update channel tests passed");
            return 0;
        }
        finally { Directory.Delete(directory, recursive: true); }
    }
}
