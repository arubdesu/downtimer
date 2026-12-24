import AppKit

/// Read-only, selectable text in a bezeled scroll view that is as tall as its text up to
/// `maximumLines` and scrolls past that.
///
/// A text view rather than a selectable `NSTextField`, because a field is selected through the
/// window's field editor, which draws in the cell's font and drops an attributed string's own:
/// italic monospace turned upright and proportional on the click. A text view selects its own
/// storage, so what is drawn is what stays drawn.
///
/// Its intrinsic height is the text's laid-out height at the current width, capped, so a layout
/// can let it shrink below that (compression resistance) and the text then scrolls. The width is
/// whatever the constraints give it, and a new width re-measures, as `WidthTrackingLabel` does.
final class TextWell: NSScrollView {
    let textView: NSTextView
    let maximumLines: Int
    private var measuredWidth: CGFloat = 0

    init(maximumLines: Int, font: NSFont, color: NSColor) {
        self.maximumLines = maximumLines
        let text = NSTextView(frame: .zero)
        text.isEditable = false
        text.isSelectable = true
        text.isRichText = false
        text.drawsBackground = false
        text.font = font
        text.textColor = color
        text.textContainerInset = NSSize(width: 2, height: 3)
        text.isVerticallyResizable = true
        text.isHorizontallyResizable = false
        text.autoresizingMask = [.width]
        text.textContainer?.widthTracksTextView = true
        textView = text
        super.init(frame: NSRect(x: 0, y: 0, width: 100, height: 20))
        hasVerticalScroller = true
        hasHorizontalScroller = false
        autohidesScrollers = true
        borderType = .bezelBorder
        drawsBackground = false
        // The clip view's size, so the width autoresizing keeps is the clip view's, no margin.
        text.frame = NSRect(origin: .zero, size: contentSize)
        text.minSize = NSSize(width: 0, height: contentSize.height)
        text.maxSize = NSSize(
            width: CGFloat.greatestFiniteMagnitude, height: .greatestFiniteMagnitude
        )
        text.textContainer?.containerSize = NSSize(
            width: contentSize.width, height: .greatestFiniteMagnitude
        )
        documentView = text
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// Replaces the text, back at its first line. The font and ink are the text view's, set once:
    /// `isRichText` is off, so the storage takes them whatever the string.
    var string: String {
        get { textView.string }
        set {
            textView.string = newValue
            textView.scroll(.zero)
            invalidateIntrinsicContentSize()
        }
    }

    private var lineHeight: CGFloat {
        guard let font = textView.font, let manager = textView.layoutManager else { return 16 }
        return manager.defaultLineHeight(for: font)
    }

    /// The frame height that shows `lines` lines of text, inset and bezel included.
    func height(showingLines lines: Int) -> CGFloat {
        frameHeight(forTextHeight: lineHeight * CGFloat(lines))
    }

    private func frameHeight(forTextHeight textHeight: CGFloat) -> CGFloat {
        let inset = textView.textContainerInset.height * 2
        let content = NSSize(width: 100, height: textHeight + inset)
        return NSScrollView.frameSize(
            forContentSize: content, horizontalScrollerClass: nil, verticalScrollerClass: nil,
            borderType: borderType, controlSize: .regular, scrollerStyle: scrollerStyle
        ).height
    }

    override var intrinsicContentSize: NSSize {
        guard let manager = textView.layoutManager, let container = textView.textContainer
        else { return NSSize(width: NSView.noIntrinsicMetric, height: height(showingLines: 1)) }
        manager.ensureLayout(for: container)
        let used = max(manager.usedRect(for: container).height, lineHeight)
        let capped = min(used, lineHeight * CGFloat(maximumLines))
        return NSSize(width: NSView.noIntrinsicMetric, height: frameHeight(forTextHeight: capped))
    }

    override func layout() {
        super.layout()
        let width = contentView.bounds.width
        if abs(width - measuredWidth) > 0.5 {
            measuredWidth = width
            invalidateIntrinsicContentSize()
        }
    }
}
