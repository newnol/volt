# Starter Extension Template

Use this directory as a starting point for developing new `mini-agent` extensions, or scaffold one with:

```bash
mini-agent ext init ./my-extension --name my-extension
mini-agent ext validate ./my-extension
```

## Files

- `manifest.json`: Declares extension name, semver API compatibility, permissions, and optional JSON Schema config.
- `__init__.py`: Implements `activate(api: ExtensionAPI)`.
- `test_extension.py`: Offline pytest verification using `ExtensionRuntime` and `ToolExecutor`.
