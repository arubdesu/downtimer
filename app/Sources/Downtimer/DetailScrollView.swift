import AppKit

/// The Resolutions pane's detail: a scroll view whose height asks for its text's, and a fade at
/// its bottom edge while there is text below the visible part.
///
/// Its share of the window alone did not grow when *More* opened, so the rest of the account sat
/// below the two visible lines and *Less* showed the same clipped paragraph. Its intrinsic height
/// is the laid-out text's, held by a vertical compression resistance below the table's floor and
/// the remove command's well: it grows into the room those leave and gives way first when the
/// window is squeezed. Its share of the window stays the height it falls back to, so a short
/// account keeps the pane it had and the outline does not jump on every selection.
///
/// Overlay scrollers draw nothing until the text is scrolled, so a pane cut off mid-account read
/// as complete. The fade is that cue: shown only while text continues below the visible part,
/// and drawn in the window's background color, so it reads as the text running on.
final class DetailScrollView: NSScrollView {
    /// The fade over the bottom edge. A sibling drawn above this view, laid over its bottom.
    let overflowCue = OverflowFade()
    private var measuredWidth: CGFloat = -1

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(
            self, selector: #selector(clipMoved), name: NSView.boundsDidChangeNotification,
            object: contentView
        )
        overflowCue.isHidden = true
        overflowCue.translatesAutoresizingMaskIntoConstraints = false
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    /// The laid-out text's height at the width the text has now.
    var textHeight: CGFloat {
        guard let text = documentView as? NSTextView, let manager = text.layoutManager,
              let container = text.textContainer, !text.string.isEmpty
        else { return 0 }
        manager.ensureLayout(for: container)
        return ceil(manager.usedRect(for: container).height + text.textContainerInset.height * 2)
    }

    override var intrinsicContentSize: NSSize {
        NSSize(width: NSView.noIntrinsicMetric, height: textHeight)
    }

    /// Whether text continues below what is visible: what the fade says.
    var overflowsBelow: Bool {
        documentVisibleRect.maxY + 0.5 < textHeight
    }

    /// Call after the text changes: its height is asked for again and the fade follows.
    func textChanged() {
        invalidateIntrinsicContentSize()
        updateCue()
    }

    override func tile() {
        super.tile()
        // A new width rewraps the text, so the height it asks for is measured again. Only on a
        // change of width, so asking again does not lay out again for nothing.
        if contentView.bounds.width != measuredWidth {
            measuredWidth = contentView.bounds.width
            invalidateIntrinsicContentSize()
        }
        updateCue()
    }

    @objc private func clipMoved() { updateCue() }

    private func updateCue() {
        let hidden = !overflowsBelow
        if overflowCue.isHidden != hidden { overflowCue.isHidden = hidden }
    }
}

/// A short gradient from clear to the window's background, which clicks pass through.
final class OverflowFade: NSView {
    static let height: CGFloat = 14

    override func draw(_ dirtyRect: NSRect) {
        let background = NSColor.windowBackgroundColor
        NSGradient(starting: background.withAlphaComponent(0), ending: background)?
            .draw(in: bounds, angle: isFlipped ? 90 : -90)
    }

    override func hitTest(_ point: NSPoint) -> NSView? { nil }
}
