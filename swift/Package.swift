// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "scribe-helpers",
    platforms: [.macOS("26.0")],
    targets: [
        .executableTarget(name: "scribe-transcribe", path: "Sources/scribe-transcribe"),
        .executableTarget(
            name: "scribe-capture-probe",
            path: "Sources/scribe-capture-probe",
            exclude: ["Info.plist"],
            linkerSettings: [
                .unsafeFlags([
                    "-Xlinker", "-sectcreate",
                    "-Xlinker", "__TEXT",
                    "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/scribe-capture-probe/Info.plist",
                ])
            ]
        ),
        .executableTarget(
            name: "scribe-cal",
            path: "Sources/scribe-cal",
            exclude: ["Info.plist"],
            linkerSettings: [
                // A bare CLI has no bundle Info.plist; EventKit refuses the TCC request
                // without a usage description, so embed one in the binary.
                .unsafeFlags([
                    "-Xlinker", "-sectcreate",
                    "-Xlinker", "__TEXT",
                    "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/scribe-cal/Info.plist",
                ])
            ]
        ),
    ]
)
