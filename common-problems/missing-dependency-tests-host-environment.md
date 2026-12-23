# Missing-dependency tests depend on unrelated installed packages

- Last verified: 2026-10-21
- Context: Python subprocess tests for several CLI entry points with different required and optional packages
- Occurrences: 1
- Last occurred: 2026-10-21

## Problem
A test expects every CLI to report a missing package when one aggregate dependency check fails. Some entry points instead print their help successfully because their own packages are installed.

## Cause
The absence of any package in a combined dependency inventory does not prove that the entry point under test needs that package. The test changes behavior with the host's optional package set.

## Solution
Choose the first required import of each entry point. In a fresh Python subprocess, install a narrow import finder that raises `ModuleNotFoundError` for that package, add the entry point's script directory to the import path, and execute it with `runpy` using its normal CLI arguments.

Assert the actual missing-package name, expected error exit code, installation guidance and absence of an uncaught traceback. Keep successful-path dependency checks separate; do not uninstall host packages or skip the error guard when packages happen to be installed.

## Validation
Five CLI entry points each returned code 2 with their deliberately missing package and installation command. The full converter test module passed with only its existing optional-library skips.

## Scope and limits
Use this for the CLI's dependency-error contract, with the required import selected from current source. This does not validate document conversion or prove that all optional packages are compatible.
