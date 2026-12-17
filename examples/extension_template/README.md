# Starter Extension Template

Use this directory as a starting point for developing new `volt` extensions, or scaffold one with:

```bash
volt ext init ./my-extension --name my-extension
volt ext validate ./my-extension
```

## Files

- `manifest.json`: Declares extension name, semver API compatibility, permissions, and optional JSON Schema config.
- `__init__.py`: Implements `activate(api: ExtensionAPI)`.
- `test_extension.py`: Offline pytest verification using `ExtensionRuntime` and `ToolExecutor`.
