//@ pragma UseQApplication
import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root

    readonly property color ink: "#15171b"
    readonly property color raised: "#23262c"
    readonly property color line: "#363a42"
    readonly property color paper: "#ece9e2"
    readonly property color dim: "#9a9da5"
    readonly property color amber: "#f0b550"
    readonly property color red: "#ec6a5e"

    property string state: "idle"
    property string text: ""
    property string detail: ""
    property int askId: 0
    property real level: 0
    property bool box: false
    property bool peek: false
    property string mode: "act"
    property string model: ""
    property var modes: []
    property var models: []
    property var past: []
    readonly property bool busy: ["working", "confirm", "ask", "hearing", "listening"].includes(state)
    readonly property bool typing: box || state === "ask"

    function send(o) {
        link.write(JSON.stringify(o) + "\n");
        link.flush();
    }

    function on(e) {
        if (e.type === "state") {
            root.askId = e.id || 0;
            root.text = e.text;
            root.detail = e.detail;
            root.state = e.state;
            if (root.busy) root.box = false;
            if (e.state === "done" || e.state === "error") away.restart(); else away.stop();
        } else if (e.type === "level") {
            root.level = e.value;
        } else if (e.type === "peek") {
            root.peek = e.on;
            if (e.on) { marker.visible = false; gonePeek.restart(); }
        } else if (e.type === "mark") {
            marker.show(e);
        } else if (e.type === "settings") {
            root.mode = e.mode;
            root.model = e.model;
            root.modes = e.modes;
            root.models = e.models;
        } else if (e.type === "history") {
            root.past = e.items.slice(0, 5);
        } else if (e.type === "box" && !root.busy) {
            root.box = !root.box;
            if (root.box) root.send({ do: "history" });
        }
    }

    Socket {
        id: link
        path: Quickshell.env("SKYHOOK_SOCKET")
        connected: true
        parser: SplitParser { onRead: data => root.on(JSON.parse(data)) }
        onConnectedChanged: {
            if (connected) root.send({ role: "ui" });
            else Qt.quit(); // the daemon starts a new overlay when it comes back
        }
    }

    Timer { id: gonePeek; interval: 50; onTriggered: root.send({ do: "hidden" }) } // two or three frames

    Timer {
        id: away
        interval: Math.min(14000, 4000 + root.text.length * 55)
        onTriggered: if (!hover.hovered) root.send({ do: "dismiss" }); else restart()
    }

    component Label: Text {
        color: root.paper
        font.family: "Noto Sans"
        font.pixelSize: 14
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }

    component Btn: Rectangle {
        id: btn
        property string label
        property color fill: root.raised
        property color fg: root.paper
        signal clicked
        implicitWidth: t.implicitWidth + 28
        implicitHeight: 34
        radius: 8
        color: area.containsMouse ? Qt.lighter(fill, 1.2) : fill
        opacity: enabled ? 1 : 0.5
        Text { id: t; anchors.centerIn: parent; text: btn.label; color: btn.fg; textFormat: Text.PlainText
               font { family: "Noto Sans"; pixelSize: 13; weight: Font.DemiBold } }
        MouseArea { id: area; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: btn.clicked() }
    }

    component Choice: RowLayout {
        id: choice
        property var options: []
        property string value
        property var names: ({})
        signal pick(string v)
        spacing: 2
        Repeater {
            model: choice.options
            Btn {
                required property string modelData
                label: choice.names[modelData] || modelData
                implicitHeight: 26
                implicitWidth: label.length * 7 + 20
                fill: choice.value === modelData ? root.line : "transparent"
                fg: choice.value === modelData ? root.paper : root.dim
                onClicked: choice.pick(modelData)
            }
        }
    }

    PanelWindow {
        id: panel
        visible: root.box || root.state !== "idle"
        anchors.bottom: true
        margins.bottom: 28
        exclusionMode: ExclusionMode.Ignore
        color: "transparent"
        implicitWidth: 560
        implicitHeight: 520
        mask: Region { item: card }
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "skyhook"
        WlrLayershell.keyboardFocus: root.typing ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None

        Rectangle {
            id: card
            readonly property bool wide: root.typing || root.state === "confirm" || body.text.length > 44
            anchors { bottom: parent.bottom; horizontalCenter: parent.horizontalCenter }
            width: wide ? 560 : Math.max(220, row.implicitWidth + 32)
            height: col.implicitHeight + 24
            radius: 14
            opacity: root.peek ? 0 : 1
            color: root.ink
            border { width: 1; color: root.state === "confirm" ? root.amber : root.line }
            HoverHandler { id: hover }

            ColumnLayout {
                id: col
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 12; leftMargin: 16; rightMargin: 16 }
                spacing: 10

                RowLayout {
                    id: row
                    visible: !root.box
                    spacing: 12
                    Layout.fillWidth: true

                    Item {
                        implicitWidth: 18; implicitHeight: 18
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 6
                        Rectangle {
                            anchors.centerIn: parent
                            width: root.state === "listening" ? 8 + root.level * 14 : 10
                            height: width; radius: width / 2
                            color: root.state === "error" ? root.red : root.state === "done" ? root.dim : root.amber
                            Behavior on width { NumberAnimation { duration: 80 } }
                            id: dot
                            SequentialAnimation on opacity {
                                running: root.state === "working" || root.state === "hearing"
                                loops: Animation.Infinite
                                onRunningChanged: if (!running) dot.opacity = 1
                                NumberAnimation { to: 0.35; duration: 600 }
                                NumberAnimation { to: 1; duration: 600 }
                            }
                        }
                    }
                    Label {
                        id: body
                        text: root.state === "confirm" ? "Allow this?\n" + root.text : root.text
                        maximumLineCount: root.state === "confirm" ? 24 : 10
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                        Layout.maximumWidth: 420
                        Layout.topMargin: 5
                    }
                    Btn {
                        visible: root.busy
                        label: "Stop"
                        implicitHeight: 30
                        Layout.alignment: Qt.AlignTop
                        onClicked: root.send({ do: "stop" })
                    }
                }

                RowLayout {
                    visible: root.state === "confirm"
                    Layout.alignment: Qt.AlignRight
                    spacing: 8
                    // A moment to read, so a click already on its way does not approve.
                    Timer { id: armed; interval: 500 }
                    Connections { target: root; function onAskIdChanged() { armed.restart() } }
                    Btn { label: "Don't allow"; onClicked: root.send({ do: "answer", id: root.askId, yes: false }) }
                    Btn {
                        label: "Allow once"; fill: root.amber; fg: root.ink
                        enabled: !armed.running
                        onClicked: root.send({ do: "answer", id: root.askId, yes: true })
                    }
                }

                Rectangle {
                    visible: root.typing
                    Layout.fillWidth: true
                    implicitHeight: Math.min(120, input.contentHeight + 22)
                    radius: 9
                    color: root.raised
                    clip: true
                    TextEdit {
                        id: input
                        anchors { fill: parent; margins: 11 }
                        color: root.paper
                        selectionColor: root.amber
                        font { family: "Noto Sans"; pixelSize: 15 }
                        wrapMode: TextEdit.Wrap
                        textFormat: TextEdit.PlainText
                        focus: true
                        Keys.onPressed: e => {
                            if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && !(e.modifiers & Qt.ShiftModifier)) {
                                e.accepted = true;
                                if (!text.trim()) return;
                                root.box = false;
                                root.send({ do: "submit", text: text });
                                text = "";
                            } else if (e.key === Qt.Key_Escape) {
                                e.accepted = true;
                                if (root.box) root.box = false; else root.send({ do: "stop" });
                            }
                        }
                    }
                    Label {
                        visible: !input.text
                        anchors { left: parent.left; verticalCenter: parent.verticalCenter; leftMargin: 11 }
                        text: root.state === "ask" ? "Your answer" : "What should I do?"
                        color: root.dim
                        font.pixelSize: 15
                    }
                    Connections {
                        target: root
                        function onTypingChanged() { if (root.typing) input.forceActiveFocus() }
                    }
                }

                RowLayout {
                    visible: root.box
                    Layout.fillWidth: true
                    Choice {
                        options: root.modes; value: root.mode
                        names: ({ act: "Do it", ask: "Ask each step", show: "Show me" })
                        onPick: v => root.send({ do: "set", key: "mode", value: v })
                    }
                    Item { Layout.fillWidth: true }
                    Choice {
                        options: root.models; value: root.model
                        onPick: v => root.send({ do: "set", key: "model", value: v })
                    }
                }

                Repeater {
                    model: root.box ? root.past : []
                    Label {
                        required property var modelData
                        Layout.fillWidth: true
                        text: modelData.request
                        color: ma.containsMouse ? root.paper : root.dim
                        font.pixelSize: 13
                        maximumLineCount: 1
                        elide: Text.ElideRight
                        MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true
                                    onClicked: { input.text = parent.modelData.request; input.cursorPosition = input.length } }
                    }
                }
            }
        }
    }

    PanelWindow {
        id: marker
        property real fx: 0
        property real fy: 0
        property string label: ""
        function show(e) {
            const s = Quickshell.screens.find(s => s.name === e.output);
            if (s) marker.screen = s;
            fx = e.x; fy = e.y; label = e.label;
            visible = true;
            pulse.restart();
            gone.restart();
        }
        visible: false
        anchors { top: true; bottom: true; left: true; right: true }
        exclusionMode: ExclusionMode.Ignore
        color: "transparent"
        mask: Region {}
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "skyhook-marker"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        Timer { id: gone; interval: root.mode === "show" ? 1300 : 450; onTriggered: marker.visible = false }

        Rectangle {
            id: ring
            property real size: 34
            width: size; height: size; radius: size / 2
            x: marker.fx * marker.width - size / 2
            y: marker.fy * marker.height - size / 2
            color: "transparent"
            border { width: 3; color: root.amber }
            NumberAnimation { id: pulse; target: ring; property: "size"; from: 64; to: 30; duration: 220; easing.type: Easing.OutCubic }
        }
        Rectangle {
            visible: marker.label !== ""
            readonly property bool flip: marker.fx > 0.7
            x: flip ? ring.x - width - 8 : ring.x + ring.size + 8
            y: Math.min(marker.height - height - 4, Math.max(4, marker.fy * marker.height - height / 2))
            width: Math.min(260, tag.implicitWidth + 16); height: 26; radius: 7
            color: root.ink
            Label { id: tag; anchors.centerIn: parent; width: Math.min(244, implicitWidth); text: marker.label
                    font.pixelSize: 12; wrapMode: Text.NoWrap; elide: Text.ElideRight }
        }
    }
}
