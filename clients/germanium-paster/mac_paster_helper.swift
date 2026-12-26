import AppKit
import Carbon
import CoreGraphics
import Foundation

/// Native macOS cursor paster + non-activating HUD toast + Ctrl+Opt+Z undo hotkey.
/// Reads JSON lines on stdin:
///   {"cmd":"paste","text":"hello world","id":"...","source":"watch","keepClipboard":false}
/// Writes `{"ok":true}` per command on stdout.
///
/// Requires standard macOS Accessibility permission (`System Settings → Privacy & Security → Accessibility`)
/// so `CGEvent` can synthesize `⌘V` and `⌘Z` into the active app. Uses Carbon `RegisterEventHotKey`
/// for `⌃⌥Z` undo so global Input Monitoring (keylogging) permission is NOT needed.

private struct PasteCommand: Decodable {
    let cmd: String
    let text: String?
    let id: String?
    let source: String?
    let keepClipboard: Bool?
    let after: String?   // "none" | "newline" (Shift+Return) | "send" (Return), after the paste lands
}

@MainActor
private final class ToastHUD {
    static let shared = ToastHUD()

    private var panel: NSPanel?
    private var label: NSTextField?
    private var hideWorkItem: DispatchWorkItem?
    fileprivate var lastPasteAt: Date = .distantPast

    func show(_ message: String, duration: TimeInterval = 3.4) {
        if panel == nil { buildPanel() }
        guard let panel, let label else { return }

        label.stringValue = message
        let screen = NSScreen.main ?? NSScreen.screens.first
        let visible = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let width: CGFloat = 380
        let fitting = label.cell?.cellSize(forBounds: NSRect(x: 0, y: 0, width: width - 28, height: 200))
            ?? NSSize(width: width - 28, height: 38)
        let height = max(46, min(140, fitting.height + 22))
        label.frame = NSRect(x: 14, y: 11, width: width - 28, height: height - 22)
        let frame = NSRect(
            x: visible.maxX - width - 18,
            y: visible.maxY - height - 18,
            width: width,
            height: height
        )
        panel.setFrame(frame, display: true)
        panel.alphaValue = 0.96
        panel.orderFrontRegardless()

        hideWorkItem?.cancel()
        let work = DispatchWorkItem { [weak panel] in
            panel?.orderOut(nil)
        }
        hideWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + duration, execute: work)
    }

    private func buildPanel() {
        let p = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 380, height: 54),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.isFloatingPanel = true
        p.level = .statusBar
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = true
        p.ignoresMouseEvents = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]

        let box = NSView(frame: p.contentView!.bounds)
        box.autoresizingMask = [.width, .height]
        box.wantsLayer = true
        box.layer?.backgroundColor = NSColor(calibratedWhite: 0.11, alpha: 0.92).cgColor
        box.layer?.cornerRadius = 12
        box.layer?.borderWidth = 1
        box.layer?.borderColor = NSColor(calibratedWhite: 1.0, alpha: 0.14).cgColor

        let tf = NSTextField(wrappingLabelWithString: "")
        tf.textColor = NSColor(calibratedWhite: 0.96, alpha: 1.0)
        tf.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        tf.backgroundColor = .clear
        tf.isBezeled = false
        tf.isEditable = false
        tf.maximumNumberOfLines = 4
        tf.lineBreakMode = .byTruncatingTail

        box.addSubview(tf)
        p.contentView = box
        self.panel = p
        self.label = tf
    }
}

private enum KeySynth {
    private static let kVK_ANSI_V: CGKeyCode = 0x09
    private static let kVK_ANSI_Z: CGKeyCode = 0x06
    private static let kVK_Return: CGKeyCode = 0x24

    static func checkAccessibilityPromptIfNeeded() -> Bool {
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        return AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
    }

    static func sendCommandChord(_ keyCode: CGKeyCode) {
        guard let src = CGEventSource(stateID: .hidSystemState),
              let down = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: true),
              let up = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) else {
            return
        }
        down.flags = .maskCommand
        up.flags = .maskCommand
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
    }

    static func sendReturn(shift: Bool) {
        guard let src = CGEventSource(stateID: .hidSystemState),
              let down = CGEvent(keyboardEventSource: src, virtualKey: kVK_Return, keyDown: true),
              let up = CGEvent(keyboardEventSource: src, virtualKey: kVK_Return, keyDown: false) else {
            return
        }
        down.flags = shift ? .maskShift : []
        up.flags = shift ? .maskShift : []
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
    }

    static func pasteText(_ text: String, keepClipboard: Bool, after: String = "none") {
        let pb = NSPasteboard.general
        let savedItems: [[(NSPasteboard.PasteboardType, Data)]] = keepClipboard ? [] : (pb.pasteboardItems ?? []).map { item in
            item.types.compactMap { t in item.data(forType: t).map { (t, $0) } }
        }

        pb.clearContents()
        pb.setString(text, forType: .string)
        if !keepClipboard {
            // Hints clipboard managers (Maccy, Paste, Raycast) not to archive transient dictation pastes.
            let transient = NSPasteboard.PasteboardType("org.nspasteboard.TransientType")
            let autoGen = NSPasteboard.PasteboardType("org.nspasteboard.AutoGeneratedType")
            pb.setData(Data(), forType: transient)
            pb.setData(Data(), forType: autoGen)
        }

        sendCommandChord(kVK_ANSI_V)

        // Return / Shift+Return after the paste has landed (Sylvia 12-26: "every time i finish dictating ... send").
        if after == "send" || after == "newline" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { KeySynth.sendReturn(shift: after == "newline") }
        }

        if !keepClipboard {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.24) {
                pb.clearContents()
                if !savedItems.isEmpty {
                    let restored: [NSPasteboardItem] = savedItems.map { pairs in
                        let pi = NSPasteboardItem()
                        for (t, d) in pairs { pi.setData(d, forType: t) }
                        return pi
                    }
                    pb.writeObjects(restored)
                }
            }
        }
    }

    static func undoLastPaste() {
        sendCommandChord(kVK_ANSI_Z)
    }
}

private var hotKeyRef: EventHotKeyRef?

private func installUndoHotKey() {
    // Ctrl + Option + Z (kVK_ANSI_Z = 0x06) triggers undo within 60s of the last dictated paste.
    var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
    let handler: EventHandlerUPP = { _, _, _ in
        Task { @MainActor in
            if Date().timeIntervalSince(ToastHUD.shared.lastPasteAt) <= 60 {
                KeySynth.undoLastPaste()
                ToastHUD.shared.lastPasteAt = .distantPast
                ToastHUD.shared.show("↺ Undid last dictated paste", duration: 2.0)
            }
        }
        return noErr
    }
    InstallEventHandler(GetApplicationEventTarget(), handler, 1, &eventType, nil, nil)
    let hotKeyID = EventHotKeyID(signature: OSType(0x50575452), id: 1) // 'PWTR'
    let modifiers = UInt32(controlKey | optionKey)
    RegisterEventHotKey(UInt32(0x06), modifiers, hotKeyID, GetApplicationEventTarget(), 0, &hotKeyRef)
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
_ = KeySynth.checkAccessibilityPromptIfNeeded()
installUndoHotKey()

DispatchQueue.global(qos: .userInteractive).async {
    while let line = readLine(strippingNewline: true) {
        if line.isEmpty { continue }
        guard let data = line.data(using: .utf8),
              let cmd = try? JSONDecoder().decode(PasteCommand.self, from: data) else {
            fputs("{\"ok\":false,\"error\":\"bad_json\"}\n", stdout)
            fflush(stdout)
            continue
        }
        if cmd.cmd == "paste", let text = cmd.text, !text.isEmpty {
            let src = cmd.source ?? "watch"
            let keep = cmd.keepClipboard ?? false
            let after = cmd.after ?? "none"
            DispatchQueue.main.sync {
                KeySynth.pasteText(text, keepClipboard: keep, after: after)
                MainActor.assumeIsolated {
                    ToastHUD.shared.lastPasteAt = Date()
                    let snippet = text.count > 96 ? String(text.prefix(96)) + "…" : text
                    ToastHUD.shared.show("⌚ Dictated (\(src)) · ⌃⌥Z undo\n\(snippet)")
                }
            }
            fputs("{\"ok\":true}\n", stdout)
            fflush(stdout)
        } else {
            fputs("{\"ok\":true}\n", stdout)
            fflush(stdout)
        }
    }
    exit(0)
}

app.run()
