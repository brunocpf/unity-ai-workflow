# Language profiles and transition

The profile follows the Editor. Unity 7 compiles scripts against .NET 10 with C# 14 by default (verified on 7000.0.0b1; introduced in alpha 22). Unity 6 compiles C# 9 against .NET Standard 2.1.

| Profile | Use | Compiler/style |
|---|---|---|
| Compatibility | Unity 6 (6000.7.0b3 reference Editor) | C# 9, netstandard2.1 pure compile, block namespaces |
| Modern evaluation | Unity 7 beta, 7000.0.0b1 or later | C# 14, .NET 10, modern style overlay |
| Modern production | A supported Unity 7 release | Same modern conventions on the shipping platforms |

At bootstrap check the requested/installed Editor and its release notes. `scaffold` reads ProjectSettings/ProjectVersion.txt and picks `csharp14` for a Unity 7 project unless a profile is already recorded. Do not reinstall/upgrade every project merely because a newer Editor exists. Commit the selected profile and pins in docs/architecture.md (toolchain section; native locks own versions); both Unity and pure harness compile the same language/API-compatible sources.

Modern defaults: file-scoped namespaces, target-typed construction and collection expressions when clear, readonly structs/records for appropriate pure values, required/init for non-Unity DTOs when validated, primary constructors for small stateless services, and C#14 field-backed properties/extensions when they simplify a concrete API. Avoid blanket rewrites or forcing every feature into the newest syntax. Unity serialization, generators, reflection/stripping, Burst and each player backend remain distinct compatibility checks.

To switch to the modern profile, move to Unity 7, set the SDK LangVersion and tooling/ide/owned-projects.json languageVersion to 14.0, target the SDK projects at net10.0, adopt [modern EditorConfig options](../starter/language-profiles/csharp14.editorconfig) into the existing owned-code section, and put the [C# 14 csc.rsp options](../starter/language-profiles/csharp14.rsp) beside each owned asmdef. Keep nullable enabled in both profiles.

`scaffold --profile csharp14` writes the CodeOrganization checker with a file-scoped namespace; check.py then enables ORG006 (block namespaces) for any languageVersion of 10 or later. The overlay sets IDE0161 and the collection-expression diagnostics (IDE0028, IDE0300–IDE0305) to warning because a `:warning` suffix on a style option alone isn't enforced by builds or `dotnet format`.

## Unity 7 build differences

- Unity compiles through MSBuild, which includes `.editorconfig` itself. A `-analyzerconfig:.editorconfig` line in any csc.rsp fails the compile with CS8700; remove it, including on a C# 9 profile.
- Generated projects are `*.gen.csproj` beside each asmdef, and the solution is named after the project folder. Ignore `*.gen.csproj`, `*.gen.props` and the root `NuGet.config` (it holds this machine's Editor path).
- Unity passes csc.rsp options to the compiler through `Library/MSBuild/ResponseFiles`; the quality check reads them there.
- The Editor writes `global.json` with its SDK and MSBuild SDK versions. Commit it rather than pinning the SDK by hand.
- An upgrade from a .NET Standard 2.1 Editor can delete its polyfills, and may surface new nullability errors and analyzer findings (CA1510, CA2263) from the newer annotations.

Migration: upgrade branch → exact Editor/packages/modules → compile/import and generated code → pure/VM tests → content/player/backend builds → check reload, performance and visuals → ADR/migration notes → merge. Do not retain C#9-only style restrictions after the project has legitimately promoted its modern profile.
