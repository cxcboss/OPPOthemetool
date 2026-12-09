// A headless native check of the app's actual selection policy and Python bridge.
import Foundation

enum SmokeError: Error { case failed(String) }

@main struct BridgeSmoke {
    static func require(_ condition: Bool, _ label: String) throws {
        guard condition else { throw SmokeError.failed(label) }
    }

    static func main() throws {
        let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let folder = root.appendingPathComponent("主题素材")
        let files = FileManager.default
        try files.createDirectory(at: folder, withIntermediateDirectories: false)
        let info = folder.appendingPathComponent("themeInfo.xml")
        let bytes = Data("<Theme><Summary>测试</Summary></Theme>".utf8)
        try bytes.write(to: info)
        try require(ThemeOperation.pack.accepts(folder) && ThemeOperation.unpack.accepts(folder), "folder")
        try require(!ThemeOperation.unpack.accepts(info), "non-theme")
        let packed = runPythonScript(mode: "pack", path: folder.path)
        guard packed.success, let file = packed.outputFile else {
            throw SmokeError.failed(packed.error ?? "pack")
        }
        let upper = root.appendingPathComponent("主题.THEME")
        try files.copyItem(at: URL(fileURLWithPath: file), to: upper)
        try require(ThemeOperation.unpack.accepts(upper) && !ThemeOperation.pack.accepts(upper), "theme")
        let unpacked = runPythonScript(mode: "unpack", path: upper.path)
        guard unpacked.success, let output = unpacked.outputFolder else {
            throw SmokeError.failed(unpacked.error ?? "unpack")
        }
        let got = try Data(contentsOf: URL(fileURLWithPath: output).appendingPathComponent("themeInfo.xml"))
        try require(got == bytes, "content")
        let failed = runPythonScript(mode: "pack", path: info.path)
        try require(!failed.success && failed.error?.isEmpty == false, "error handling")
        print("✅ 原生选择策略、Swift → Python 打包/解包及错误反馈通过")
    }
}
