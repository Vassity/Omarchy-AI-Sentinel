import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "omarchy-ai-sentinel"

  Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  property var aiData: ({
    "status": "idle",
    "badge_text": "AI",
    "server_count": 0,
    "gpu_available": false,
    "gpu_name": "",
    "gpu_temp_c": null,
    "gpu_power_w": null,
    "total_ai_vram_mib": 0,
    "total_ai_vram_gb": "0 MB",
    "system_vram_gb": "0 GB",
    "gpu_used_gb": "0 GB",
    "gpu_free_gb": "0 GB",
    "gpu_total_gb": "0 GB",
    "gpu_free_mib": 0,
    "gpu_used_pct": 0,
    "ai_vram_pct": 0,
    "system_vram_pct": 0,
    "free_vram_pct": 100,
    "gpu_compute_pct": 0,
    "is_warning": false,
    "ram_total_gb": "0 GB",
    "ram_used_gb": "0 GB",
    "ram_free_gb": "0 GB",
    "total_ai_ram_gb": "0 MB",
    "system_ram_gb": "0 GB",
    "ram_used_pct": 0,
    "ai_ram_pct": 0,
    "system_ram_pct": 0,
    "free_ram_pct": 100,
    "is_ram_warning": false,
    "fit_recommendation": "",
    "presets": [],
    "servers": [],
    "recent_events": []
  })

  readonly property string scriptPath: Qt.resolvedUrl("scripts/ai-sampler.py").toString().replace(/^(qs|file):\/\//, "")
  readonly property bool opened: panelLoader.item ? panelLoader.item.opened === true : false
  readonly property bool popoutSwitchClosing: panelLoader.item ? panelLoader.item.popoutSwitchClosing === true : false
  readonly property bool showVramInBar: root.setting("showVramInBar", false) === true
  readonly property bool hasPressureWarning: root.aiData.is_warning === true || root.aiData.is_ram_warning === true

  property bool refreshQueued: false
  readonly property bool isRefreshing: samplerProcess.running || refreshQueued

  function neutralizeMarkup(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
  }

  function open() {
    if (panelLoader.item) {
      panelLoader.item.open()
      root.refresh()
    }
  }

  function close() {
    if (panelLoader.item) panelLoader.item.close()
  }

  function toggle() {
    if (panelLoader.item) {
      if (typeof panelLoader.item.toggle === "function") {
        panelLoader.item.toggle()
      } else if (panelLoader.item.opened) {
        panelLoader.item.close()
      } else {
        panelLoader.item.open()
      }
      if (panelLoader.item.opened) {
        root.refresh()
      }
    }
  }

  onOpenedChanged: {
    if (root.opened) {
      root.refresh()
    }
  }

  ShellIpc {
    target: "omarchy-ai-sentinel"

    function refresh(): void { root.broadcast("refresh") }
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
  }

  function closeForPopoutSwitch() {
    if (panelLoader.item) panelLoader.item.closeForPopoutSwitch()
  }

  function injectPanel() {
    if (!panelLoader.item) return
    panelLoader.item.bar = root.bar
    panelLoader.item.anchorItem = button
    panelLoader.item.hostWidget = root
    panelLoader.item.parentWidget = root
    panelLoader.item.aiData = root.aiData
    panelLoader.item.isSamplerRefreshing = root.isRefreshing
  }

  function refresh() {
    if (samplerProcess.running) {
      root.refreshQueued = true
    } else {
      samplerProcess.running = true
    }
  }

  onBarChanged: injectPanel()
  onAiDataChanged: {
    if (panelLoader.item) {
      panelLoader.item.aiData = root.aiData
    }
  }
  onIsRefreshingChanged: {
    if (panelLoader.item) {
      panelLoader.item.isSamplerRefreshing = root.isRefreshing
    }
  }

  function getRounding(r) {
    return Style.cornerRadius > 0 ? Math.min(Style.cornerRadius, Style.space(r)) : Style.space(r)
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Loader {
    id: panelLoader
    active: true
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
    }
  }

  Process {
    id: samplerProcess
    command: ["python3", root.scriptPath]
    stdout: StdioCollector {
      id: samplerOut
      waitForEnd: true
      onStreamFinished: {
        try {
          var parsed = JSON.parse(samplerOut.text)
          if (
            parsed && typeof parsed === "object" && !Array.isArray(parsed)
            && "status" in parsed && "server_count" in parsed && Array.isArray(parsed.servers)
          ) {
            root.aiData = parsed
          }
        } catch (e) {
          if (samplerOut.text && samplerOut.text.trim().length > 0) {
            console.warn("[AI Sentinel] sampler JSON parse error:", e)
          }
        }

        if (root.refreshQueued) {
          root.refreshQueued = false
          Qt.callLater(function() {
            if (!samplerProcess.running) {
              samplerProcess.running = true
            }
          })
        }
      }
    }
    stderr: StdioCollector {
      id: samplerErr
      waitForEnd: true
      onStreamFinished: {
        if (samplerErr.text && samplerErr.text.trim().length > 0) {
          console.warn("[AI Sentinel] sampler stderr:", samplerErr.text.trim())
        }
      }
    }
  }

  Timer {
    id: pollTimer
    interval: root.opened ? 1500 : 4000
    running: true
    repeat: true
    onTriggered: root.refresh()
  }

  Component.onCompleted: root.refresh()

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "🧠"
    labelText: root.showVramInBar
      ? ((root.aiData.server_count > 0 && (root.aiData.total_ai_vram_mib || 0) > 0)
        ? (root.aiData.total_ai_vram_gb || "")
        : (root.aiData.gpu_available ? (root.aiData.gpu_used_gb || "") : ""))
      : ""
    tooltipText: root.aiData.server_count > 0
      ? root.neutralizeMarkup(
          strings.t("title", "AI Sentinel") + ": " + (root.aiData.badge_text || "AI")
          + (root.aiData.gpu_available ? " (" + (root.aiData.gpu_used_pct || 0) + "%)" : "")
        )
      : root.neutralizeMarkup(
          root.aiData.gpu_available
            ? strings.t("title", "AI Sentinel") + " (" + strings.t("idle", "Idle") + ") • " + (root.aiData.gpu_used_gb || "0 GB") + " / " + (root.aiData.gpu_total_gb || "0 GB")
            : strings.t("title", "AI Sentinel") + " (" + strings.t("idle", "Idle") + ")"
        )
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.LeftButton) root.toggle()
    }

    // Active status dot indicator
    Rectangle {
      visible: root.aiData.server_count > 0 || root.hasPressureWarning
      width: Style.space(8)
      height: Style.space(8)
      radius: root.getRounding(4)
      color: root.hasPressureWarning
        ? Commons.Color.urgent
        : ((root.aiData.gpu_used_pct || 0) >= 70 ? Commons.Color.warning : Commons.Color.accent)
      anchors.top: parent.top
      anchors.right: parent.right
      anchors.topMargin: Style.space(4)
      anchors.rightMargin: Style.space(4)
    }
  }
}
