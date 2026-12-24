import AppKit

/// A wrapping label that tells Auto Layout how wide it is.
///
/// An `NSTextField` sizes itself for `preferredMaxLayoutWidth`, and at 0 that is one line as wide
/// as the whole string. In the Resolutions window that showed the command, note and Re-check
/// outcome as one truncated line; in Settings the "Tool paths" sentence's one-line width became
/// the content's minimum width, and the window grew past the edge of the display to fit it.
/// Tracking the width the constraints gave it lets the text wrap, and a low horizontal
/// compression resistance lets the constraints give it less than its whole string.
final class WidthTrackingLabel: NSTextField {
    override func layout() {
        super.layout()
        let width = bounds.width
        if width > 0, abs(preferredMaxLayoutWidth - width) > 0.5 {
            preferredMaxLayoutWidth = width
            invalidateIntrinsicContentSize()
        }
    }
}
