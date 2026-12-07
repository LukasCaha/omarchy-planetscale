import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Panel {
  id: root
  moduleName: "lukascaha.planetscale"
  ipcTarget: "lukascaha.planetscale"
  manageIpc: false

  property var anchorItem: null
  property var hostWidget: null
  readonly property var barIdentity: hostWidget || root

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  property var status: ({})
  property string tone: "ok"
  property string tooltipText: "PlanetScale"
  property string openUrl: ""
  property string lastGoodTooltip: ""
  property string lastSuccessText: ""
  property string staleNote: ""
  property string tokenNote: ""
  property var pinIds: ["p99"]
  property string metricPeriod: "1h"
  property string chartTab: "latency"
  property string activeBranch: "main"
  property bool copiedFlash: false
  readonly property var periodOptions: ["15m", "1h", "6h", "1d", "7d"]
  readonly property color warnColor: Commons.Color.warning
  readonly property color mutedColor: Commons.Color.muted
  readonly property string barStatusText: {
    if (root.tone === "offline") return strings.t("bar.offline")
    if (root.tone === "token") return strings.t("bar.token")
    return ""
  }

  readonly property var chartList: {
    var charts = root.status ? root.status.charts : []
    return charts && charts.length ? charts : []
  }
  readonly property var activeChart: {
    var charts = root.chartList
    for (var i = 0; i < charts.length; i++) {
      if (charts[i] && charts[i].id === root.chartTab) return charts[i]
    }
    return charts.length > 0 ? charts[0] : null
  }
  readonly property string activeChartId: activeChart && activeChart.id ? activeChart.id : ""
  readonly property var activeSeries: activeChart && activeChart.series ? activeChart.series : []

  readonly property color foreground: Commons.Color.popups.text
  readonly property color urgent: Commons.Color.urgent
  readonly property color dim: Util.alpha(foreground, 0.62)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string fetchScript: scriptPath(Qt.resolvedUrl("fetch.py"))
  readonly property var deployItems: status.deployItems || []
  readonly property var numberRows: status.numbers || []
  readonly property var branchList: status.branches || []
  readonly property bool needsToken: status.needsToken === true
  readonly property bool showBody: {
    var problem = root.status.error
    return problem === undefined || problem === null || problem === "" || root.staleNote !== ""
  }
  readonly property bool showActivity: {
    var flags = String(root.status.flags || "")
    return flags !== "" && flags.indexOf("No resize") !== 0
  }
  readonly property int queryErrorCount: Number(status.queryErrorCount || 0)
  readonly property string queryErrorSql: String(status.queryErrorSql || "")

  // Curated high-signal metrics for the 3-column stat grid. Unavailable metrics
  // and redundant QPM are omitted so every cell carries signal.
  readonly property var gridMetrics: {
    var order = ["p99", "p95", "qps", "cpu", "memory", "disk", "lag", "errors"]
    var rows = root.numberRows
    var byId = {}
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i]
      if (!r || !r.id) continue
      var val = String(r.value || "")
      if (val === "" || val.indexOf("unavailable") >= 0) continue
      byId[r.id] = r
    }
    var out = []
    for (var j = 0; j < order.length; j++) {
      if (byId[order[j]]) out.push(byId[order[j]])
    }
    return out
  }

  readonly property string barPinText: {
    if (root.barStatusText !== "") return root.barStatusText
    var rows = root.numberRows
    var parts = []
    for (var p = 0; p < root.pinIds.length; p++) {
      for (var i = 0; i < rows.length; i++) {
        if (rows[i] && rows[i].id === root.pinIds[p] && rows[i].pin)
          parts.push(rows[i].pin)
      }
    }
    return parts.join("  ")
  }

  property string databaseName: "PlanetScale"
  property string branchName: "main"
  property bool startupHardened: false
  property bool pendingRefresh: false
  property int fetchGeneration: 0

  function sanitizeText(value, maxLen) {
    var limit = maxLen || 120
    var cleaned = String(value || "").replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, " ")
    var compact = cleaned.replace(/\s+/g, " ").trim()
    if (compact.length <= limit) return compact
    return compact.substring(0, limit - 1) + "…"
  }

  function neutralizeMarkup(value, maxLen) {
    return root.sanitizeText(value, maxLen).replace(/</g, "\u2039").replace(/>/g, "\u203a")
  }

  function isValidSlug(value) {
    var text = String(value || "").trim()
    if (!text || text === "." || text === "..") return false
    return /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(text)
  }

  function clearTokenInput() {
    if (tokenField.text !== "") tokenField.text = ""
    saveProc.secret = ""
  }

  function textOr(value, fallback) {
    var text = root.sanitizeText(value, 80)
    if (text === "") return fallback
    return text
  }

  function syncNames(data) {
    var configuredDatabase = setting("database", "")
    var configuredBranch = root.activeBranch || setting("branch", "main")
    root.databaseName = root.textOr(data ? data["name"] : "", configuredDatabase ? root.sanitizeText(configuredDatabase, 80) : "PlanetScale")
    root.branchName = root.textOr(data ? data["branch"] : "", configuredBranch ? root.sanitizeText(configuredBranch, 80) : "main")
  }

  function scriptPath(url) {
    var text = String(url)
    if (text.indexOf("file://") === 0) text = text.substring(7)
    return decodeURIComponent(text)
  }

  function safeUrl(url) {
    var text = String(url || "")
    if (!text || text.length > 2048) return ""
    if (/[\s'"`;\\\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/.test(text))
      return ""
    if (!/^https:\/\/app\.planetscale\.com(?::443)?(?:\/[^\s]*)?$/i.test(text))
      return ""
    var authorityEnd = text.indexOf("/", 8)
    var authority = authorityEnd >= 0 ? text.substring(8, authorityEnd) : text.substring(8)
    if (authority.indexOf("@") >= 0) return ""
    return text
  }

  function openExternalUrl(url) {
    var clean = root.safeUrl(url)
    if (clean === "") return
    Util.execArgv(["xdg-open", clean])
  }

  function copySql(sql) {
    var text = root.sanitizeText(sql, 400)
    if (!text || copyProc.running) return
    copyProc.payload = text
    copyProc.stdinEnabled = true
    copyProc.command = ["wl-copy"]
    copyProc.running = true
    root.copiedFlash = true
    copyResetTimer.restart()
  }

  function readPinIds() {
    var source = root.settings || {}
    var metrics = source.barMetrics
    if (metrics !== undefined && metrics !== null) {
      var chosen = []
      var length = metrics.length || 0
      for (var i = 0; i < length && chosen.length < 2; i++) {
        if (metrics[i]) chosen.push(String(metrics[i]))
      }
      return chosen
    }
    if (source.barMetric) return [String(source.barMetric)]
    return ["p99"]
  }

  function readPeriod() {
    var value = String((root.settings || {}).metricPeriod || "")
    for (var i = 0; i < root.periodOptions.length; i++) {
      if (root.periodOptions[i] === value) return value
    }
    return "1h"
  }

  function chartColor(seriesId) {
    if (seriesId === "p99" || seriesId === "qps" || seriesId === "cpu") return Commons.Color.accent
    if (seriesId === "p95" || seriesId === "memory") return root.warnColor
    return root.dim
  }

  function chartReadout(series, index) {
    if (!series) return ""
    var points = series.points || []
    var chosen = index
    if (chosen < 0) chosen = points.length - 1
    if (chosen < 0 || chosen >= points.length) return ""
    var value = points[chosen]
    if (value === null || value === undefined || value === "") return ""
    var unit = root.activeChart && root.activeChart.unit ? root.activeChart.unit : ""
    return String(value) + unit
  }

  function chartHoverTime(chart, index) {
    if (!chart || index < 0) return ""
    var stamps = chart.timestamps || []
    if (index >= stamps.length) return ""
    var sec = Number(stamps[index])
    if (!isFinite(sec) || sec <= 0) return ""
    var dt = new Date(sec * 1000)
    var loc = Qt.locale(Commons.I18n.formatLocale)
    var fmt = root.metricPeriod === "7d" ? "MMM d HH:mm" : "HH:mm"
    return dt.toLocaleString(loc, fmt)
  }

  function formatCompactMetricValue(row) {
    var val = String(row.value || "")
    // Shorten "16 B used, 51 GiB free" -> "16 B / 51 GiB" for crisp grid cards
    if (row.id === "disk" && val.indexOf(" used, ") > 0) {
      return val.replace(" used, ", " / ").replace(" free", "")
    }
    if (row.id === "errors") {
      if (val === "none") return "0"
      return val.replace(" fingerprints", "").replace(" fingerprint", "")
    }
    return val
  }

  function rowsIn(group) {
    var rows = root.numberRows
    var out = []
    for (var i = 0; i < rows.length; i++) {
      if (rows[i] && rows[i].group === group) out.push(rows[i])
    }
    return out
  }

  function isPinned(metricId) {
    for (var i = 0; i < root.pinIds.length; i++) {
      if (root.pinIds[i] === metricId) return true
    }
    return false
  }

  function persistSettings(values) {
    var source = root.settings || {}
    if (!source.database && !source.organization) return
    var entry = { id: root.moduleName }
    for (var key in source) {
      if (Object.prototype.hasOwnProperty.call(source, key) && key !== "id" && key !== "barMetric")
        entry[key] = source[key]
    }
    for (var name in values) {
      if (Object.prototype.hasOwnProperty.call(values, name))
        entry[name] = values[name]
    }
    root.settings = entry
    if (root.hostWidget && "settings" in root.hostWidget) root.hostWidget.settings = entry
    if (root.bar && root.bar.shell && typeof root.bar.shell.updateEntryInline === "function")
      root.bar.shell.updateEntryInline(root.moduleName, entry)
  }

  function persistPins(ids) {
    root.persistSettings({ barMetrics: ids })
  }

  function setPeriod(value) {
    if (!value || value === root.metricPeriod) return
    root.metricPeriod = value
    root.persistSettings({ metricPeriod: value })
    root.fetchGeneration += 1
    root.refresh()
  }

  function cyclePeriod(delta) {
    var idx = root.periodOptions.indexOf(root.metricPeriod)
    if (idx < 0) idx = 1
    var next = Math.max(0, Math.min(root.periodOptions.length - 1, idx + delta))
    root.setPeriod(root.periodOptions[next])
  }

  function cycleChartTab(delta) {
    var charts = root.chartList
    if (charts.length <= 1) return
    var idx = 0
    for (var i = 0; i < charts.length; i++) {
      if (charts[i] && charts[i].id === root.activeChartId) { idx = i; break }
    }
    var next = (idx + delta + charts.length) % charts.length
    if (charts[next] && charts[next].id) root.chartTab = charts[next].id
  }

  function setBranch(branch) {
    if (!root.isValidSlug(branch) || branch === root.activeBranch) return
    root.activeBranch = branch
    root.branchName = branch
    root.persistSettings({ branch: branch })
    root.fetchGeneration += 1
    root.refresh()
  }

  function togglePin(metricId) {
    if (!metricId) return
    var pin = ""
    for (var i = 0; i < root.numberRows.length; i++) {
      if (root.numberRows[i] && root.numberRows[i].id === metricId)
        pin = root.numberRows[i].pin || ""
    }
    if (!pin) return
    var next = []
    var removed = false
    var current = root.pinIds
    var length = current ? (current.length || 0) : 0
    for (var i = 0; i < length; i++) {
      if (String(current[i]) === String(metricId)) removed = true
      else if (current[i]) next.push(String(current[i]))
    }
    if (!removed) {
      if (next.length >= 2) next.shift()
      next.push(String(metricId))
    }
    root.pinIds = next
    root.persistPins(next)
  }

  function refresh() {
    if (root.bar && root.bar.sessionLocked) return
    if (fetchProc.running) {
      root.pendingRefresh = true
      return
    }
    root.pendingRefresh = false
    var org = String(setting("organization", "")).trim()
    var database = String(setting("database", "")).trim()
    var rawBranch = String(root.activeBranch || setting("branch", "main") || "main").trim()
    var branch = root.isValidSlug(rawBranch) ? rawBranch : "main"
    if (!org || !database) {
      var pending = !root.settings || Object.keys(root.settings).length === 0
      if (pending) return
      // Run fetch.py once on startup even when unconfigured so token directory
      // and legacy temp file hardening still executes.
      if (!root.startupHardened) {
        root.startupHardened = true
        fetchProc.handled = false
        fetchProc.generation = root.fetchGeneration
        fetchProc.command = ["python3", "-I", root.fetchScript, "", "", branch, root.metricPeriod]
        fetchProc.running = true
        fetchWatchdog.restart()
        return
      }
      applyPayload({
        name: database || "PlanetScale",
        tone: "bad",
        tooltip: strings.t("error.missingSettings"),
        url: "",
        error: "missing settings",
        state: "",
        flags: "",
        schemaRecommendations: null,
        branch: branch,
        branches: [],
        deployLines: [],
        deployItems: [],
        metrics: [],
        querySummary: "",
        queryDetail: ""
      })
      return
    }
    if (!root.isValidSlug(org) || !root.isValidSlug(database)) {
      applyPayload({
        name: root.sanitizeText(database, 80) || "PlanetScale",
        tone: "bad",
        tooltip: strings.t("error.missingSettings"),
        url: "",
        error: "invalid settings",
        state: "",
        flags: "",
        schemaRecommendations: null,
        branch: branch,
        branches: [],
        deployLines: [],
        deployItems: [],
        metrics: [],
        querySummary: "",
        queryDetail: ""
      })
      return
    }
    root.startupHardened = true
    fetchProc.handled = false
    fetchProc.generation = root.fetchGeneration
    fetchProc.command = ["python3", "-I", root.fetchScript, org, database, branch, root.metricPeriod]
    fetchProc.running = true
    fetchWatchdog.restart()
  }

  function applyPayload(data) {
    if (!Util.isPlainObject(data)) {
      data = {
        name: root.sanitizeText(root.setting("database", "PlanetScale"), 80),
        tone: "bad",
        tooltip: strings.t("error.badJson"),
        url: "",
        error: "bad json",
        deployLines: [],
        deployItems: [],
        metrics: []
      }
    }
    if (data.error) {
      var isToken = data.needsToken === true || data.errorKind === "token"
      var isNetwork = !isToken && (data.errorKind === "network" || data.tone === "offline")
      if (root.lastGoodTooltip !== "" && !isToken) {
        root.tone = isNetwork ? "offline" : "bad"
        root.staleNote = (isNetwork ? strings.t("error.offlineStale") : strings.t("error.stale")).arg(root.lastSuccessText)
        if (isNetwork) root.tooltipText = root.neutralizeMarkup(data.tooltip || data.error, 300)
        return
      }
      root.tone = isToken ? "token" : (isNetwork ? "offline" : "bad")
      root.tooltipText = root.neutralizeMarkup(data.tooltip || data.error, 300)
      root.openUrl = ""
      root.status = data
      root.syncNames(data)
      root.staleNote = ""
      return
    }
    root.status = data
    root.syncNames(data)
    root.tone = String(data.tone || "ok")
    var stateText = root.neutralizeMarkup(data.state, 40)
    root.tooltipText = root.neutralizeMarkup(root.databaseName, 80) + (stateText ? " · " + stateText : "")
    root.openUrl = root.safeUrl(data.url)
    root.lastGoodTooltip = root.sanitizeText(data.tooltip || "", 500)
    var loc = Qt.locale(Commons.I18n.formatLocale)
    root.lastSuccessText = new Date().toLocaleTimeString(loc, "HH:mm")
    root.staleNote = ""
  }

  function applyRaw(raw, generation) {
    if (generation !== undefined && generation !== root.fetchGeneration) return
    var text = String(raw || "").trim()
    var line = text
    var splitAt = text.lastIndexOf("\n")
    if (splitAt >= 0) line = text.substring(splitAt + 1)
    try {
      var parsed = JSON.parse(line)
      if (!Util.isPlainObject(parsed)) throw new Error("not an object")
      root.applyPayload(parsed)
    } catch (e) {
      root.applyPayload({
        name: root.sanitizeText(root.setting("database", "PlanetScale"), 80),
        tone: "bad",
        tooltip: strings.t("error.badJson"),
        url: "",
        error: "bad json",
        deployLines: [],
        deployItems: [],
        metrics: []
      })
    }
  }

  function saveToken() {
    if (saveProc.running) return
    var value = String(tokenField.text || "").trim()
    tokenField.text = ""
    if (!value) {
      root.tokenNote = strings.t("token.pasteFirst")
      return
    }
    root.tokenNote = strings.t("token.saving")
    saveProc.handled = false
    saveProc.secret = value
    saveProc.stdinEnabled = true
    saveProc.command = ["python3", "-I", root.fetchScript, "--save-token"]
    saveProc.running = true
    saveWatchdog.restart()
  }

  function applySave(raw) {
    saveProc.secret = ""
    var text = String(raw || "").trim()
    var line = text
    var splitAt = text.lastIndexOf("\n")
    if (splitAt >= 0) line = text.substring(splitAt + 1)
    try {
      var data = JSON.parse(line)
      if (!Util.isPlainObject(data)) throw new Error("not an object")
      var fallback = data.ok === true ? strings.t("token.saved") : strings.t("token.saveError")
      root.tokenNote = root.sanitizeText(data.message || fallback, 240)
      if (data.ok === true) {
        root.clearTokenInput()
        root.refresh()
      }
    } catch (e) {
      root.tokenNote = strings.t("token.saveError")
    }
  }

  function openDashboard() {
    root.openExternalUrl(root.openUrl)
  }

  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function")
      return root.bar.switchPanelFrom(root.barIdentity, direction)
    return false
  }

  function open() {
    root.controller.show()
    root.refresh()
  }

  function toggle() {
    if (root.opened) root.close()
    else root.open()
  }

  onOpenedChanged: {
    if (!opened) {
      root.clearTokenInput()
      root.tokenNote = ""
    }
  }

  onNeedsTokenChanged: {
    if (!needsToken) root.clearTokenInput()
  }

  Connections {
    target: root.bar
    function onSessionLockedChanged() {
      if (root.bar && root.bar.sessionLocked) root.clearTokenInput()
    }
  }

  onSettingsChanged: {
    root.pinIds = root.readPinIds()
    root.metricPeriod = root.readPeriod()
    var configuredBranch = String(setting("branch", "main") || "main").trim()
    root.activeBranch = root.isValidSlug(configuredBranch) ? configuredBranch : "main"
    root.refresh()
  }

  Component.onCompleted: {
    root.pinIds = root.readPinIds()
    root.metricPeriod = root.readPeriod()
    var configuredBranch = String(setting("branch", "main") || "main").trim()
    root.activeBranch = root.isValidSlug(configuredBranch) ? configuredBranch : "main"
  }

  Timer {
    id: copyResetTimer
    interval: 1400
    onTriggered: root.copiedFlash = false
  }

  Timer {
    id: fetchWatchdog
    interval: 45000
    repeat: false
    onTriggered: {
      if (fetchProc.running) {
        fetchProc.running = false
        root.applyPayload({
          name: root.sanitizeText(root.setting("database", "PlanetScale"), 80),
          tone: "offline",
          errorKind: "network",
          tooltip: "PlanetScale API is unreachable.",
          url: "",
          error: "timeout",
          deployLines: [],
          deployItems: [],
          metrics: []
        })
      }
    }
  }

  Timer {
    id: saveWatchdog
    interval: 15000
    repeat: false
    onTriggered: {
      if (saveProc.running) {
        saveProc.secret = ""
        saveProc.running = false
        root.tokenNote = strings.t("token.saveError")
      }
    }
  }

  Timer {
    interval: Math.round(Util.clamp(root.setting("refreshIntervalSec", 60), 30, 3600)) * 1000
    running: !(root.bar && root.bar.sessionLocked)
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  Process {
    id: fetchProc
    property bool handled: false
    property int generation: 0
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        fetchProc.handled = true
        fetchWatchdog.stop()
        root.applyRaw(text, fetchProc.generation)
      }
    }
    onRunningChanged: {
      if (!running) {
        fetchWatchdog.stop()
        if (root.pendingRefresh) {
          root.pendingRefresh = false
          Qt.callLater(root.refresh)
        }
      }
    }
    onExited: {
      fetchWatchdog.stop()
      if (!handled) root.applyRaw("", generation)
    }
  }

  Process {
    id: saveProc
    property string secret: ""
    property bool handled: false
    stdinEnabled: true
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        saveProc.handled = true
        saveWatchdog.stop()
        root.applySave(text)
      }
    }
    onStarted: {
      if (stdinEnabled) {
        write(secret + "\n")
        secret = ""
        stdinEnabled = false
      }
    }
    onRunningChanged: {
      if (!running) {
        secret = ""
        saveWatchdog.stop()
      }
    }
    onExited: {
      secret = ""
      saveWatchdog.stop()
      if (!handled) root.tokenNote = strings.t("token.saveError")
    }
  }

  Process {
    id: copyProc
    property string payload: ""
    stdinEnabled: true
    onStarted: {
      if (stdinEnabled) {
        write(payload)
        payload = ""
        stdinEnabled = false
      }
    }
    onRunningChanged: {
      if (!running) payload = ""
    }
    onExited: payload = ""
  }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(396))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(540))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      blocked: tokenField.activeFocus
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(key) {
        if (key === "r" || key === "R") root.refresh()
        else if (key === "o" || key === "O") root.openDashboard()
        else if (key === "[") root.cyclePeriod(-1)
        else if (key === "]") root.cyclePeriod(1)
      }
      Keys.onLeftPressed: function(event) {
        root.cycleChartTab(Commons.I18n.rightToLeft ? 1 : -1)
        event.accepted = true
      }
      Keys.onRightPressed: function(event) {
        root.cycleChartTab(Commons.I18n.rightToLeft ? -1 : 1)
        event.accepted = true
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          x: Style.spacing.hairline
          width: panelFlick.width - Style.spacing.hairline * 2
          spacing: Style.space(10)

          PanelHero {
            width: parent.width
            title: root.neutralizeMarkup(root.databaseName, 80)
            meta: {
              if (root.staleNote !== "") return root.neutralizeMarkup(root.staleNote, 120)
              var org = root.neutralizeMarkup(root.setting("organization", ""), 80)
              if (root.lastSuccessText !== "" && !root.needsToken)
                return org !== "" ? org + " · " + root.lastSuccessText : root.lastSuccessText
              return org
            }
            detail: root.neutralizeMarkup(root.status.state || "", 40)
            foreground: root.foreground
            fontFamily: root.fontFamily

            iconComponent: Component {
              PlanetScaleLogo {
                iconSize: Style.font.display
                color: (root.tone === "bad" || root.tone === "token")
                  ? root.urgent
                  : (root.tone === "warn" ? root.warnColor : (root.tone === "offline" ? root.mutedColor : root.foreground))
              }
            }

            trailingControl: Component {
              Row {
                spacing: Style.space(4)

                RefreshButton {
                  busy: fetchProc.running
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  tooltipText: strings.t("action.refresh")
                  onClicked: root.refresh()
                }

                PanelActionButton {
                  iconText: "󰏌"
                  tooltipText: strings.t("action.openBrowser")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  enabled: root.openUrl !== ""
                  onClicked: root.openDashboard()
                }
              }
            }
          }

          // Compact branch & activity strip
          Flow {
            width: parent.width
            spacing: Style.space(6)
            visible: root.showBody

            Repeater {
              model: root.branchList.length > 0 ? root.branchList : [root.branchName]
              delegate: BorderSurface {
                id: branchPill
                required property string modelData
                readonly property bool selected: modelData === root.branchName
                readonly property bool interactive: root.branchList.length > 1

                implicitWidth: branchRow.implicitWidth + Style.space(12)
                implicitHeight: branchRow.implicitHeight + Style.space(4)
                radius: Style.cornerRadius
                color: selected
                  ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
                  : (branchMouse.containsMouse && interactive ? Style.hoverFillFor(root.foreground, Commons.Color.accent) : "transparent")
                borderSpec: selected
                  ? Border.flat(Util.alpha(Commons.Color.accent, 0.45), 1)
                  : Border.flat(Util.alpha(root.foreground, 0.16), 1)
                Behavior on color { ColorAnimation { duration: Style.duration(80) } }

                Row {
                  id: branchRow
                  anchors.centerIn: parent
                  spacing: Style.space(4)

                  Text {
                    text: "󰘬"
                    textFormat: Text.PlainText
                    color: branchPill.selected ? Commons.Color.accent : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    anchors.verticalCenter: parent.verticalCenter
                  }

                  Text {
                    text: root.sanitizeText(branchPill.modelData, 64)
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    width: Math.min(implicitWidth, Style.space(160))
                    color: branchPill.selected ? root.foreground : root.dim
                    font.bold: branchPill.selected
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    anchors.verticalCenter: parent.verticalCenter
                  }
                }

                MouseArea {
                  id: branchMouse
                  anchors.fill: parent
                  hoverEnabled: branchPill.interactive
                  enabled: branchPill.interactive
                  cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                  onClicked: root.setBranch(branchPill.modelData)
                }
              }
            }

            Repeater {
              model: root.rowsIn("state")
              delegate: BorderSurface {
                id: statePill
                required property var modelData
                readonly property bool pinned: root.isPinned(modelData && modelData.id ? modelData.id : "")
                implicitWidth: stateLabel.implicitWidth + Style.space(12)
                implicitHeight: stateLabel.implicitHeight + Style.space(4)
                radius: Style.cornerRadius
                color: pinned
                  ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
                  : (stateMouse.containsMouse ? Style.hoverFillFor(root.foreground, Commons.Color.accent) : "transparent")
                borderSpec: Border.flat(Util.alpha(root.foreground, 0.16), 1)

                Text {
                  id: stateLabel
                  anchors.centerIn: parent
                  text: (statePill.pinned ? "● " : "") + (statePill.modelData.label || "") + " " + (statePill.modelData.value || "")
                  textFormat: Text.PlainText
                  color: statePill.pinned ? Commons.Color.accent : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }

                MouseArea {
                  id: stateMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.togglePin(statePill.modelData.id || "")
                }
              }
            }

            Text {
              visible: root.showActivity
              text: root.status.flags || ""
              textFormat: Text.PlainText
              color: root.warnColor
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              height: Style.space(20)
              verticalAlignment: Text.AlignVCenter
            }
          }

          Text {
            visible: !root.needsToken && root.status.error !== undefined && root.status.error !== null && root.status.error !== "" && root.staleNote === ""
            width: parent.width
            text: root.tooltipText
            textFormat: Text.PlainText
            wrapMode: Text.WordWrap
            color: root.tone === "offline" ? root.mutedColor : root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }

          Column {
            visible: root.needsToken
            width: parent.width
            spacing: Style.space(6)

            PanelSectionHeader {
              text: strings.t("section.token")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Text {
              width: parent.width
              text: root.tooltipText
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            TextField {
              id: tokenField
              width: parent.width
              password: true
              maximumLength: 400
              placeholderText: strings.t("token.placeholder")
              foreground: root.foreground
              font.family: root.fontFamily
              verticalPadding: Style.space(4)
              onAccepted: root.saveToken()
              Keys.onEscapePressed: function(event) {
                focus = false
                keyCatcher.forceActiveFocus()
                event.accepted = true
              }
            }

            Text {
              visible: root.tokenNote !== ""
              width: parent.width
              text: root.tokenNote
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
          }

          // Chart section: 1-row controls + area-filled plot + live hover timestamp legend
          Column {
            id: chartBlock
            width: parent.width
            spacing: Style.space(6)
            visible: root.showBody && root.chartList.length > 0

            PanelSeparator { width: parent.width; foreground: root.foreground }

            Item {
              width: parent.width
              height: Math.max(tabRow.implicitHeight, periodRow.implicitHeight)

              Row {
                id: tabRow
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(2)

                Repeater {
                  model: root.chartList
                  delegate: BorderSurface {
                    id: tabBtn
                    required property var modelData
                    readonly property bool active: modelData.id === root.activeChartId
                    implicitWidth: tabLabel.implicitWidth + Style.space(10)
                    implicitHeight: tabLabel.implicitHeight + Style.space(4)
                    radius: Style.cornerRadius
                    borderSpec: Border.none()
                    color: active
                      ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
                      : (tabMouse.containsMouse ? Style.hoverFillFor(root.foreground, Commons.Color.accent) : "transparent")
                    Behavior on color { ColorAnimation { duration: Style.duration(80) } }

                    Text {
                      id: tabLabel
                      anchors.centerIn: parent
                      text: tabBtn.modelData.label || ""
                      textFormat: Text.PlainText
                      color: tabBtn.active ? Style.selectedStateColor(root.foreground, Commons.Color.accent) : root.dim
                      font.bold: tabBtn.active
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                    }

                    MouseArea {
                      id: tabMouse
                      anchors.fill: parent
                      hoverEnabled: true
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.chartTab = tabBtn.modelData.id || ""
                    }
                  }
                }
              }

              Row {
                id: periodRow
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(2)

                Repeater {
                  model: root.periodOptions
                  delegate: BorderSurface {
                    id: periodBtn
                    required property string modelData
                    readonly property bool active: modelData === root.metricPeriod
                    implicitWidth: periodLabel.implicitWidth + Style.space(8)
                    implicitHeight: periodLabel.implicitHeight + Style.space(4)
                    radius: Style.cornerRadius
                    borderSpec: Border.none()
                    color: active
                      ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
                      : (periodMouse.containsMouse ? Style.hoverFillFor(root.foreground, Commons.Color.accent) : "transparent")
                    Behavior on color { ColorAnimation { duration: Style.duration(80) } }

                    Text {
                      id: periodLabel
                      anchors.centerIn: parent
                      text: periodBtn.modelData
                      textFormat: Text.PlainText
                      color: periodBtn.active ? Style.selectedStateColor(root.foreground, Commons.Color.accent) : root.dim
                      font.bold: periodBtn.active
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                    }

                    MouseArea {
                      id: periodMouse
                      anchors.fill: parent
                      hoverEnabled: true
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.setPeriod(periodBtn.modelData)
                    }
                  }
                }
              }
            }

            ChartPlot {
              id: plot
              width: parent.width
              height: Style.space(86)
              chart: root.activeChart
              foreground: root.foreground
              accentColor: Commons.Color.accent
              warningColor: root.warnColor
            }

            Item {
              width: parent.width
              height: Math.max(legendRow.implicitHeight, hoverTimeText.implicitHeight)
              visible: root.activeSeries.length > 0

              Row {
                id: legendRow
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(10)

                Repeater {
                  model: root.activeSeries
                  delegate: Row {
                    required property var modelData
                    spacing: Style.space(4)

                    Rectangle {
                      width: Style.space(8)
                      height: Style.space(2)
                      radius: height / 2
                      anchors.verticalCenter: parent.verticalCenter
                      color: root.chartColor(modelData.id || "")
                    }

                    Text {
                      text: {
                        var label = modelData.label || ""
                        var value = root.chartReadout(modelData, plot.hoverIndex)
                        return plot.hoverIndex < 0 || value === "" ? label : label + " " + value
                      }
                      textFormat: Text.PlainText
                      color: plot.hoverIndex >= 0 ? root.foreground : root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      anchors.verticalCenter: parent.verticalCenter
                    }
                  }
                }
              }

              Text {
                id: hoverTimeText
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: plot.hoverIndex >= 0 ? root.chartHoverTime(root.activeChart, plot.hoverIndex) : plot.peakLabel
                textFormat: Text.PlainText
                color: plot.hoverIndex >= 0 ? Commons.Color.accent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }
          }

          // Scannable 3-column stat grid (click any card to pin to bar)
          Column {
            width: parent.width
            spacing: Style.space(6)
            visible: root.showBody && root.gridMetrics.length > 0

            PanelSeparator { width: parent.width; foreground: root.foreground }

            Grid {
              id: statGrid
              width: parent.width
              columns: 3
              columnSpacing: Style.space(6)
              rowSpacing: Style.space(6)

              Repeater {
                model: root.gridMetrics
                delegate: StatCard {
                  width: Math.floor((statGrid.width - statGrid.columnSpacing * 2) / 3)
                }
              }
            }
          }

          // Open deploys (only shown when non-empty; clickable to open in browser)
          Column {
            width: parent.width
            spacing: Style.space(4)
            visible: root.showBody && root.deployItems.length > 0

            PanelSeparator { width: parent.width; foreground: root.foreground }
            PanelSectionHeader {
              text: strings.t("section.deploys")
              foreground: root.foreground
              fontFamily: root.fontFamily
            }

            Repeater {
              model: root.deployItems
              delegate: BorderSurface {
                id: deployRow
                required property var modelData
                readonly property bool hasUrl: root.safeUrl(modelData.url) !== ""
                width: column.width
                implicitHeight: deployInner.implicitHeight + Style.space(8)
                radius: Style.cornerRadius
                borderSpec: Border.none()
                color: deployMouse.containsMouse && hasUrl
                  ? Style.hoverFillFor(root.foreground, Commons.Color.accent)
                  : Style.normalFillFor(root.foreground, Commons.Color.accent)
                Behavior on color { ColorAnimation { duration: Style.duration(80) } }

                Item {
                  id: deployInner
                  anchors.fill: parent
                  anchors.leftMargin: Style.space(8)
                  anchors.rightMargin: Style.space(8)
                  implicitHeight: Math.max(deployTitle.implicitHeight, deployState.implicitHeight)

                  Row {
                    anchors.left: parent.left
                    anchors.right: deployState.left
                    anchors.rightMargin: Style.space(8)
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Style.space(6)

                    Rectangle {
                      width: Style.space(6)
                      height: Style.space(6)
                      radius: width / 2
                      anchors.verticalCenter: parent.verticalCenter
                      color: deployRow.modelData.tone === "bad"
                        ? root.urgent
                        : (deployRow.modelData.tone === "warn" ? root.warnColor : Commons.Color.accent)
                    }

                    Text {
                      id: deployTitle
                      width: Math.max(0, parent.width - Style.space(12))
                      text: deployRow.modelData.label || ""
                      textFormat: Text.PlainText
                      elide: Text.ElideRight
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                    }
                  }

                  Text {
                    id: deployState
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, Style.space(110))
                    text: root.sanitizeText(deployRow.modelData.state || "", 40)
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                MouseArea {
                  id: deployMouse
                  anchors.fill: parent
                  hoverEnabled: deployRow.hasUrl
                  enabled: deployRow.hasUrl
                  cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                  onClicked: root.openExternalUrl(deployRow.modelData.url)
                }

                PanelToolTip {
                  visible: deployRow.hasUrl && deployMouse.containsMouse
                  text: strings.t("hint.openDeploy")
                  fontFamily: root.fontFamily
                }
              }
            }
          }

          // Top error query (only shown when errors > 0; click to copy SQL)
          Column {
            width: parent.width
            spacing: Style.space(4)
            visible: root.showBody && root.queryErrorSql !== ""

            PanelSeparator { width: parent.width; foreground: root.foreground }

            Item {
              width: parent.width
              height: errorHeader.implicitHeight

              PanelSectionHeader {
                id: errorHeader
                anchors.left: parent.left
                text: strings.t("section.topError")
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              Text {
                anchors.right: parent.right
                anchors.verticalCenter: errorHeader.verticalCenter
                text: root.copiedFlash
                  ? strings.t("hint.copied")
                  : strings.tn("query.errors", root.queryErrorCount).arg(Commons.I18n.formatNumber(root.queryErrorCount))
                textFormat: Text.PlainText
                color: root.copiedFlash ? Commons.Color.accent : root.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                Behavior on color { ColorAnimation { duration: Style.duration(120) } }
              }
            }

            BorderSurface {
              id: sqlCard
              width: parent.width
              implicitHeight: sqlText.implicitHeight + Style.space(10)
              radius: Style.cornerRadius
              color: sqlMouse.pressed
                ? Style.pressedFillFor(root.foreground, Commons.Color.accent)
                : (sqlMouse.containsMouse ? Style.hoverFillFor(root.foreground, Commons.Color.accent) : Style.normalFillFor(root.foreground, Commons.Color.accent))
              borderSpec: Border.flat(Util.alpha(root.copiedFlash ? Commons.Color.accent : root.foreground, root.copiedFlash ? 0.55 : 0.14), 1)
              Behavior on color { ColorAnimation { duration: Style.duration(80) } }

              Text {
                id: sqlText
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Style.space(8)
                anchors.rightMargin: Style.space(8)
                text: root.queryErrorSql
                textFormat: Text.PlainText
                elide: Text.ElideRight
                maximumLineCount: 2
                wrapMode: Text.WrapAnywhere
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              MouseArea {
                id: sqlMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.copySql(root.queryErrorSql)
              }

              PanelToolTip {
                visible: sqlMouse.containsMouse
                text: root.copiedFlash ? strings.t("hint.copied") : strings.t("hint.copySql")
                fontFamily: root.fontFamily
              }
            }
          }
        }
      }
    }
  }

  component StatCard: BorderSurface {
    id: card
    required property var modelData
    readonly property bool pinned: root.isPinned(modelData && modelData.id ? modelData.id : "")
    readonly property bool pinnable: !!(modelData && modelData.pin)
    readonly property bool isAlert: modelData && modelData.id === "errors" && root.queryErrorCount > 0

    implicitHeight: cardCol.implicitHeight + Style.space(10)
    radius: Style.cornerRadius
    color: cardMouse.pressed && pinnable
      ? Style.pressedFillFor(root.foreground, Commons.Color.accent)
      : (pinned
        ? Style.selectedFillFor(root.foreground, Commons.Color.accent)
        : (cardMouse.containsMouse && pinnable
          ? Style.hoverFillFor(root.foreground, Commons.Color.accent)
          : Style.normalFillFor(root.foreground, Commons.Color.accent)))
    borderSpec: pinned
      ? Border.flat(Util.alpha(Commons.Color.accent, 0.5), 1)
      : Border.flat(Util.alpha(root.foreground, cardMouse.containsMouse && pinnable ? 0.25 : 0.1), 1)
    Behavior on color { ColorAnimation { duration: Style.duration(80) } }

    Rectangle {
      visible: card.pinned
      width: Style.space(5)
      height: Style.space(5)
      radius: width / 2
      color: Commons.Color.accent
      anchors.top: parent.top
      anchors.right: parent.right
      anchors.topMargin: Style.space(6)
      anchors.rightMargin: Style.space(6)
    }

    Column {
      id: cardCol
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(8)
      anchors.rightMargin: Style.space(8)
      spacing: Style.space(2)

      Text {
        width: parent.width - (card.pinned ? Style.space(10) : 0)
        text: String(card.modelData.label || "").toUpperCase()
        textFormat: Text.PlainText
        elide: Text.ElideRight
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Math.max(9, Style.font.caption - 1)
        font.letterSpacing: 0.6
      }

      Text {
        width: parent.width
        text: root.formatCompactMetricValue(card.modelData)
        textFormat: Text.PlainText
        elide: Text.ElideRight
        color: card.isAlert ? root.urgent : root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
      }
    }

    MouseArea {
      id: cardMouse
      anchors.fill: parent
      hoverEnabled: card.pinnable
      enabled: card.pinnable
      cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
      onClicked: root.togglePin(card.modelData.id || "")
    }

    PanelToolTip {
      visible: card.pinnable && cardMouse.containsMouse
      text: card.pinned ? strings.t("hint.unpin") : strings.t("hint.pin")
      fontFamily: root.fontFamily
    }
  }

  component RefreshButton: BorderSurface {
    id: btn
    property bool busy: false
    property color foreground: root.foreground
    property string fontFamily: root.fontFamily
    property string tooltipText: "Refresh"
    property real fontSize: Style.font.icon
    property real size: Math.round(Math.max(Style.space(22), fontSize + Style.spacing.sm * 2)) | 1
    property bool justFinished: false
    signal clicked()

    onBusyChanged: {
      if (!busy) {
        justFinished = true
        finishFlash.restart()
      }
    }

    Timer {
      id: finishFlash
      interval: Style.duration(260)
      onTriggered: btn.justFinished = false
    }

    implicitWidth: size
    implicitHeight: size
    radius: Style.cornerRadius
    borderSpec: Border.none()

    readonly property bool _hot: mouse.containsMouse && !btn.busy
    color: mouse.pressed && !btn.busy
      ? Style.pressedFillFor(btn.foreground, Commons.Color.accent)
      : (_hot ? Style.hoverFillFor(btn.foreground, Commons.Color.accent) : "transparent")
    Behavior on color { ColorAnimation { duration: Style.duration(80) } }

    scale: mouse.pressed && !btn.busy ? 0.92 : 1.0
    Behavior on scale { NumberAnimation { duration: Style.duration(90); easing.type: Easing.OutCubic } }

    Text {
      id: glyph
      x: Math.round((btn.width - width) / 2)
      y: Math.round((btn.height - height) / 2)
      textFormat: Text.PlainText
      text: "󰑐"
      color: btn.justFinished ? Commons.Color.accent : btn.foreground
      font.family: btn.fontFamily
      font.pixelSize: btn.fontSize
      opacity: btn.busy ? 0 : 1
      scale: btn.busy ? 0.85 : 1.0
      Behavior on color { ColorAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic } }
      Behavior on opacity { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
      Behavior on scale { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
    }

    Row {
      id: dots
      anchors.centerIn: parent
      spacing: Math.max(2, Math.round(Style.space(2)))
      opacity: btn.busy ? 1 : 0
      scale: btn.busy ? 1.0 : 0.85
      Behavior on opacity { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
      Behavior on scale { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }

      Repeater {
        model: 3
        delegate: Rectangle {
          id: dot
          required property int index
          property real dotSize: Math.max(2, Math.round(Style.space(3)))
          width: dotSize
          height: dotSize
          radius: dotSize / 2
          color: Commons.Color.accent
          opacity: 0.35

          SequentialAnimation {
            running: btn.busy && Style.duration(600) > 0
            loops: Animation.Infinite
            PauseAnimation { duration: Style.duration(dot.index * 130) }
            ParallelAnimation {
              NumberAnimation { target: dot; property: "opacity"; to: 1.0; duration: Style.duration(220); easing.type: Easing.OutCubic }
              NumberAnimation { target: dot; property: "scale"; to: 1.2; duration: Style.duration(220); easing.type: Easing.OutCubic }
            }
            ParallelAnimation {
              NumberAnimation { target: dot; property: "opacity"; to: 0.3; duration: Style.duration(260); easing.type: Easing.OutCubic }
              NumberAnimation { target: dot; property: "scale"; to: 0.85; duration: Style.duration(260); easing.type: Easing.OutCubic }
            }
            PauseAnimation { duration: Style.duration((2 - dot.index) * 130) }
            onRunningChanged: {
              if (!running) {
                dot.opacity = btn.busy ? 0.9 : 0.35
                dot.scale = 1.0
              }
            }
          }
        }
      }
    }

    MouseArea {
      id: mouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: btn.busy ? Qt.ArrowCursor : Qt.PointingHandCursor
      onClicked: if (!btn.busy) btn.clicked()
    }

    PanelToolTip {
      visible: btn.tooltipText !== "" && mouse.containsMouse
      text: btn.busy ? strings.t("action.refreshing") : btn.tooltipText
      fontFamily: btn.fontFamily
    }
  }

  component ChartPlot: Canvas {
    id: plot
    property var chart: null
    property color foreground: Commons.Color.popups.text
    property color accentColor: Commons.Color.accent
    property color warningColor: Commons.Color.warning
    property int hoverIndex: -1

    readonly property int pointCount: {
      var series = chart && chart.series ? chart.series : []
      var count = 0
      var maxSeries = Math.min(series.length, 8)
      for (var i = 0; i < maxSeries; i++) {
        var points = series[i] && series[i].points ? series[i].points : []
        var len = Math.min(points.length, 128)
        if (len > count) count = len
      }
      return count
    }

    readonly property real peakValue: {
      var series = chart && chart.series ? chart.series : []
      var maxValue = 0
      var maxSeries = Math.min(series.length, 8)
      for (var s = 0; s < maxSeries; s++) {
        var points = series[s].points || []
        var len = Math.min(points.length, 128)
        for (var i = 0; i < len; i++) {
          var v = sample(points[i])
          if (!isNaN(v) && v > maxValue) maxValue = v
        }
      }
      if (chart && chart.scale === "percent") maxValue = Math.max(100, maxValue)
      return maxValue
    }

    readonly property string peakLabel: {
      if (!chart || peakValue <= 0) return ""
      var unit = chart.unit || ""
      var shown = peakValue >= 100 ? Math.round(peakValue) : (peakValue >= 10 ? Math.round(peakValue * 10) / 10 : Math.round(peakValue * 100) / 100)
      return "max " + String(shown) + unit
    }

    function sample(value) {
      if (value === null || value === undefined || value === "") return NaN
      var number = Number(value)
      return (isFinite(number) && number >= 0) ? number : NaN
    }

    function xAt(index, count) {
      if (count <= 1) return width / 2
      return index * (width - 1) / (count - 1)
    }

    onChartChanged: {
      hoverIndex = -1
      requestPaint()
    }
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    onForegroundChanged: requestPaint()
    onAccentColorChanged: requestPaint()
    onWarningColorChanged: requestPaint()
    onHoverIndexChanged: requestPaint()

    onPaint: {
      var ctx = getContext("2d")
      ctx.clearRect(0, 0, width, height)
      var series = chart && chart.series ? chart.series : []
      var count = plot.pointCount
      if (!series.length || count === 0 || width < 2 || height < 2) return

      var maxValue = plot.peakValue > 0 ? plot.peakValue : 1

      function yAt(value) {
        var rawY = height - 3 - (value / maxValue) * (height - 6)
        return Math.max(2, Math.min(height - 2, rawY))
      }

      // Subtle horizontal guide lines
      ctx.strokeStyle = Qt.rgba(plot.foreground.r, plot.foreground.g, plot.foreground.b, 0.1)
      ctx.lineWidth = 1
      for (var grid = 0; grid <= 2; grid++) {
        var gy = Math.round(yAt(maxValue * grid / 2)) + 0.5
        ctx.beginPath()
        ctx.moveTo(0, gy)
        ctx.lineTo(width, gy)
        ctx.stroke()
      }

      // Soft area fill under the primary (last) series
      var primary = series[series.length - 1]
      var primaryPoints = primary && primary.points ? primary.points : []
      var primaryColor = root.chartColor(primary && primary.id ? primary.id : "")
      var firstX = -1
      var lastX = -1
      ctx.beginPath()
      var fillStarted = false
      for (var p = 0; p < primaryPoints.length; p++) {
        var pv = plot.sample(primaryPoints[p])
        if (isNaN(pv)) continue
        var px = plot.xAt(p, count)
        var py = yAt(pv)
        if (!fillStarted) {
          firstX = px
          ctx.moveTo(px, py)
          fillStarted = true
        } else {
          ctx.lineTo(px, py)
        }
        lastX = px
      }
      if (fillStarted && lastX > firstX) {
        ctx.lineTo(lastX, height - 2)
        ctx.lineTo(firstX, height - 2)
        ctx.closePath()
        var grad = ctx.createLinearGradient(0, 0, 0, height)
        grad.addColorStop(0, Qt.rgba(primaryColor.r, primaryColor.g, primaryColor.b, 0.18))
        grad.addColorStop(1, Qt.rgba(primaryColor.r, primaryColor.g, primaryColor.b, 0.0))
        ctx.fillStyle = grad
        ctx.fill()
      }

      // Series lines
      ctx.lineJoin = "round"
      ctx.lineCap = "round"
      for (var seriesIndex = 0; seriesIndex < series.length; seriesIndex++) {
        var line = series[seriesIndex].points || []
        ctx.beginPath()
        ctx.strokeStyle = root.chartColor(series[seriesIndex].id || "")
        ctx.lineWidth = seriesIndex === series.length - 1 ? 1.8 : 1.2
        var started = false
        for (var point = 0; point < line.length; point++) {
          var sample = plot.sample(line[point])
          if (isNaN(sample)) {
            started = false
            continue
          }
          var x = plot.xAt(point, count)
          var y = yAt(sample)
          if (!started) {
            ctx.moveTo(x, y)
            started = true
          } else {
            ctx.lineTo(x, y)
          }
        }
        ctx.stroke()
      }

      if (plot.hoverIndex < 0 || plot.hoverIndex >= count) return
      var hoverX = plot.xAt(plot.hoverIndex, count)
      ctx.strokeStyle = Qt.rgba(plot.foreground.r, plot.foreground.g, plot.foreground.b, 0.3)
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(hoverX, 0)
      ctx.lineTo(hoverX, height)
      ctx.stroke()
      for (var mark = 0; mark < series.length; mark++) {
        var marked = series[mark].points || []
        var markedValue = plot.sample(marked[plot.hoverIndex])
        if (isNaN(markedValue)) continue
        ctx.fillStyle = root.chartColor(series[mark].id || "")
        ctx.beginPath()
        ctx.arc(hoverX, yAt(markedValue), 2.8, 0, Math.PI * 2)
        ctx.fill()
      }
    }

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      enabled: plot.pointCount > 0
      onPositionChanged: function(mouse) {
        var count = plot.pointCount
        if (count <= 1) {
          plot.hoverIndex = 0
          return
        }
        var index = Math.round(mouse.x / Math.max(1, width) * (count - 1))
        if (index < 0) index = 0
        if (index > count - 1) index = count - 1
        plot.hoverIndex = index
      }
      onExited: plot.hoverIndex = -1
    }
  }
}
