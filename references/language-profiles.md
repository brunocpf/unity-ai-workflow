# Language profiles

The profile follows the Editor. **Unity 7 is the default:** scripts compile against .NET 10 with C# 14 (verified on 7000.0.0b1; introduced in alpha 22). Unity 6.7 LTS is the supported fallback and compiles C# 9 against .NET Standard 2.1.

| Profile | Editor | Compiler/style |
|---|---|---|
| `csharp14` (default) | Unity 7, 7000.0.0b1 or later | C# 14, .NET 10, file-scoped namespaces |
| `csharp9` | Unity 6.7 LTS (6000.7) | C# 9, netstandard2.1 pure compile, block namespaces |

Unity 7 is in beta. Build new work on it, but a game that has to ship before Unity 7 has a production release stays on 6.7 LTS.

At bootstrap check the requested/installed Editor and its release notes. `scaffold` reads ProjectSettings/ProjectVersion.txt and picks `csharp14` for a Unity 7 project unless a profile is already recorded. Do not reinstall/upgrade every project merely because a newer Editor exists. Commit the selected profile and pins in docs/architecture.md (toolchain section; native locks own versions); both Unity and pure harness compile the same language/API-compatible sources.

Modern defaults: file-scoped namespaces, target-typed construction and collection expressions when clear, readonly structs/records for appropriate pure values, required/init for non-Unity DTOs when validated, primary constructors for small stateless services, and C#14 field-backed properties/extensions when they simplify a concrete API. Avoid blanket rewrites or forcing every feature into the newest syntax. Unity serialization, generators, reflection/stripping, Burst and each player backend remain distinct compatibility checks.

## What scaffold writes

The starter files are the Unity 7 form. For a 6000.x project (or `--profile csharp9`), `scaffold` switches to [the Unity 6 csc.rsp](../starter/language-profiles/csharp9.rsp), LangVersion 9.0, block namespaces, and leaves out [the C# 14 EditorConfig rules](../starter/language-profiles/csharp14.editorconfig). Otherwise it appends those rules to `.editorconfig`. Those rules set IDE0161 and the collection-expression diagnostics (IDE0028, IDE0300–IDE0305) to warning because a `:warning` suffix on a style option alone isn't enforced by builds or `dotnet format`. check.py enables ORG006 (block namespaces) for any languageVersion of 10 or later.

## Moving a Unity 6 project to Unity 7

Set the SDK LangVersion and tooling/ide/owned-projects.json languageVersion to 14.0, target the SDK projects at net10.0, add the C# 14 EditorConfig rules in place of the `block_scoped` line, and reduce every owned csc.rsp to [the Unity 7 form](../starter/csc.rsp). Then follow the build differences below. Keep nullable enabled.

## Unity 7 build differences

- Unity compiles through MSBuild, which includes `.editorconfig` itself. A `-analyzerconfig:.editorconfig` line in any csc.rsp fails the compile with CS8700; remove it.
- Generated projects are `*.gen.csproj` beside each asmdef, and the solution is named after the project folder. Ignore `*.gen.csproj`, `*.gen.props` and the root `NuGet.config` (it holds this machine's Editor path).
- The [IDE regeneration hook](ide.md) is for Unity 6; Unity 7 projects take their settings from csc.rsp.
- Unity passes csc.rsp options to the compiler through `Library/MSBuild/ResponseFiles`; the quality check reads them there.
- A player build can rewrite the generated solution without the Editor assemblies, and the quality check then fails with "<assembly> is missing from <solution>". Close Unity, delete `Library/MSBuild` and reopen the project to regenerate it.
- The Editor writes `global.json` with its SDK and MSBuild SDK versions. Commit it rather than pinning the SDK by hand.
- An upgrade from a .NET Standard 2.1 Editor can delete its polyfills, and may surface new nullability errors and analyzer findings (CA1510, CA2263) from the newer annotations.

Upgrade order: upgrade branch → exact Editor/packages/modules → compile/import and generated code → pure/VM tests → content/player/backend builds → check reload, performance and visuals → ADR/migration notes → merge. Do not keep C# 9-only style restrictions after the move.
