import SwiftUI
import UniformTypeIdentifiers

enum ThemeOperation: String {
    case unpack, pack

    var label: String { self == .unpack ? "解包" : "打包" }
    var inputLabel: String { self == .unpack ? "选择主题或文件夹" : "选择主题文件夹" }

    func accepts(_ url: URL) -> Bool {
        let kind = try? url.resourceValues(forKeys: [.isDirectoryKey, .isRegularFileKey])
        return kind?.isDirectory == true ||
            (self == .unpack && kind?.isRegularFile == true && url.pathExtension.lowercased() == "theme")
    }
}

struct UnpackView: View {
    var body: some View { ThemeJobView(operation: .unpack) }
}

struct PackView: View {
    var body: some View { ThemeJobView(operation: .pack) }
}

// Both tabs share the same input, busy, retry, and output states.
private struct ThemeJobView: View {
    let operation: ThemeOperation
    @State private var source: URL?
    @State private var output: URL?
    @State private var failure: String?
    @State private var busy = false
    @State private var targeted = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Button(action: choose) {
                VStack(spacing: 8) {
                    Image(systemName: "folder")
                        .font(.title2)
                    Text(source?.lastPathComponent ?? operation.inputLabel)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .frame(maxWidth: .infinity, minHeight: 104)
                .contentShape(Rectangle())
            }
            .buttonStyle(.bordered)
            .disabled(busy)
            .overlay(RoundedRectangle(cornerRadius: 6)
                .stroke(targeted && !busy ? Color.accentColor : .clear, lineWidth: 2)
                .allowsHitTesting(false))
            .onDrop(of: [.fileURL], isTargeted: $targeted, perform: receiveDrop)
            .accessibilityLabel(operation.inputLabel)

            if let failure = failure {
                Label(failure, systemImage: "exclamationmark.triangle")
                    .foregroundColor(.red)
                    .textSelection(.enabled)
                    .font(.callout)
            }
            if let url = output {
                HStack(spacing: 8) {
                    Image(systemName: "checkmark.circle.fill")
                        .foregroundColor(.green)
                    Text(url.lastPathComponent)
                        .lineLimit(2)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                    Spacer(minLength: 8)
                    Button("在访达中显示") {
                        NSWorkspace.shared.activateFileViewerSelecting([url])
                    }
                }
            }
            Spacer(minLength: 0)
            HStack(spacing: 8) {
                if busy {
                    ProgressView().controlSize(.small)
                    Text("正在" + operation.label + "…").foregroundColor(.secondary)
                }
                Spacer(minLength: 8)
                Button("开始" + operation.label, action: run)
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
                    .disabled(busy || source == nil)
            }
        }
        .padding(24)
    }

    private func choose() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = operation == .unpack
        panel.allowsMultipleSelection = false
        if operation == .unpack, let type = UTType(filenameExtension: "theme") {
            panel.allowedContentTypes = [.folder, type]
        }
        if panel.runModal() == .OK, let url = panel.url {
            select(url)
        }
    }

    private func receiveDrop(_ items: [NSItemProvider]) -> Bool {
        guard !busy, items.count == 1, let item = items.first,
              item.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) else { return false }
        item.loadDataRepresentation(forTypeIdentifier: UTType.fileURL.identifier) { data, _ in
            DispatchQueue.main.async {
                guard !busy else { return }
                select(data.flatMap { URL(dataRepresentation: $0, relativeTo: nil) })
            }
        }
        return true
    }

    private func select(_ url: URL?) {
        output = nil
        guard let url = url, url.isFileURL, operation.accepts(url) else {
            source = nil
            failure = operation.inputLabel
            return
        }
        source = url
        failure = nil
    }

    private func run() {
        guard !busy, let input = source else { return }
        busy = true
        output = nil
        failure = nil
        DispatchQueue.global(qos: .userInitiated).async {
            let result = runPythonScript(mode: operation.rawValue, path: input.path)
            DispatchQueue.main.async {
                busy = false
                if result.success, let path = result.outputFile ?? result.outputFolder {
                    output = URL(fileURLWithPath: path)
                    source = nil
                } else {
                    failure = result.error ?? (operation.label + "失败")
                }
            }
        }
    }
}

struct PythonResult {
    var success: Bool
    var message: String?
    var error: String?
    var outputFolder: String?
    var outputFile: String?
}

func getPythonScriptPath() -> String? {
    // 打包后的应用从 Resources 中读取 processor.py，与仓库中保持唯一一份逻辑
    if let bundlePath = Bundle.main.path(forResource: "processor", ofType: "py"),
       FileManager.default.fileExists(atPath: bundlePath) {
        return bundlePath
    }
    return nil
}

func runPythonScript(mode: String, path: String, parentPath: String? = nil) -> PythonResult {
    var result = PythonResult(success: false, message: nil, error: nil, outputFolder: nil, outputFile: nil)

    let pythonPath = "/usr/bin/python3"

    guard let scriptPath = getPythonScriptPath() else {
        result.error = "应用资源中缺少 processor.py，请重新构建应用"
        return result
    }

    guard FileManager.default.isExecutableFile(atPath: pythonPath) else {
        result.error = "未找到系统 Python3。请在终端执行 xcode-select --install 安装 Command Line Tools 后重试"
        return result
    }

    var args = ["-I", "-B", scriptPath, mode, path]
    if let parent = parentPath {
        args.append(parent)
    }

    let process = Process()
    process.executableURL = URL(fileURLWithPath: pythonPath)
    process.arguments = args

    // The CLI returns exactly one JSON object. One stream also drains interpreter
    // startup errors without blocking on a second full pipe.
    let stream = Pipe()
    process.standardOutput = stream
    process.standardError = stream

    do {
        try process.run()
        let data = stream.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            result.success = process.terminationStatus == 0 && json["success"] as? Bool == true
            result.message = json["message"] as? String
            result.error = json["error"] as? String
            result.outputFolder = json["output_folder"] as? String
            result.outputFile = json["output_file"] as? String
        } else {
            let raw = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            if raw.contains("developer tools") || raw.contains("Command Line Tools") {
                result.error = "请先安装 Xcode 命令行工具"
            } else {
                result.error = raw.isEmpty ? "未收到处理结果" : raw
            }
        }

    } catch {
        result.error = "启动Python失败: \(error.localizedDescription)"
    }

    return result
}

#if swift(>=5.9) && !COMMAND_LINE_BUILD
#Preview {
    UnpackView()
}
#endif
