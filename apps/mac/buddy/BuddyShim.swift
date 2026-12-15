// Spacedive's CompanionManager: only the state the overlay window reads.
// Spacedive (Python) drives it with JSON lines on stdin; see main.swift.
import AppKit
import AVFoundation
import Combine
import QuartzCore
import SwiftUI

enum CompanionVoiceState {
    case idle
    case listening
    case processing
    case responding
}

enum DS {
    enum Colors {
        static let overlayCursorBlue = SD.blue  // one blue everywhere (Design.swift)
    }
}

@MainActor
final class CompanionManager: ObservableObject {
    @Published var voiceState: CompanionVoiceState = .idle
    @Published var currentAudioPowerLevel: CGFloat = 0 {
        didSet { audioPowerLevelUpdatedAt = CACurrentMediaTime() }
    }
    /// When the last level arrived; the overlay lets a stale level fall back to 0.
    var audioPowerLevelUpdatedAt: CFTimeInterval = 0
    /// Bumped on every point command (so pointing twice at the same spot still flies), with Spacedive's id
    /// for the {"event":"landed"} ack.
    @Published var pointRequestCount = 0
    var pointRequestID: String?
    @Published var detectedElementScreenLocation: CGPoint?
    @Published var detectedElementDisplayFrame: CGRect?
    @Published var detectedElementBubbleText: String?

    // No onboarding video in Spacedive.
    @Published var onboardingVideoPlayer: AVPlayer?
    @Published var onboardingVideoOpacity: Double = 0
    @Published var showOnboardingPrompt = false
    @Published var onboardingPromptText = ""
    @Published var onboardingPromptOpacity: Double = 0

    func setupOnboardingVideo() {}
    func tearDownOnboardingVideo() {}

    func clearDetectedElementLocation() {
        detectedElementScreenLocation = nil
        detectedElementDisplayFrame = nil
        detectedElementBubbleText = nil
    }

    /// Point at a spot given in top-left global coordinates (Accessibility/CG frames, screenshot space).
    func point(topLeftX x: CGFloat, y: CGFloat, label: String?, id: String? = nil) {
        guard let primary = NSScreen.screens.first else { return }
        let appKit = appKitPoint(topLeft: CGPoint(x: x, y: y), primaryHeight: primary.frame.height)
        // The display that holds the point, else the nearest one (a control half off an edge of a second display
        // used to fall back to the primary display, where the buddy then flew to a spot that is not on it).
        let screens = NSScreen.screens
        let screen = screens[displayIndex(topLeft: CGPoint(x: x, y: y), frames: screens.map(\.frame), primaryHeight: primary.frame.height)]
        detectedElementBubbleText = (label?.isEmpty ?? true) ? nil : label
        detectedElementDisplayFrame = screen.frame
        detectedElementScreenLocation = appKit
        if pointRequestID != nil { reportLanded(skipped: true) }  // a newer point replaces one still in flight
        pointRequestID = id
        pointRequestCount += 1
    }

    /// Tells Spacedive the buddy reached the point (or did not fly: skipped), so the click can follow.
    func reportLanded(skipped: Bool = false) {
        guard let id = pointRequestID else { return }
        pointRequestID = nil
        var ev: [String: Any] = ["event": "landed", "id": id]
        if skipped { ev["skipped"] = true }
        emit(ev)
    }
}
