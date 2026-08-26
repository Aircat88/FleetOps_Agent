"""Prompt contract for declared project verification."""

DESCRIPTION = (
    "Run one test, lint, build, typecheck, or custom verification declared in the current "
    "project's fleetops.verification.json. Use the declared command ID only after a requested "
    "change or when the user explicitly asks for verification. This Tool may create normal build "
    "artifacts and is governed as an effectful action. A passing exit code proves only that the "
    "declared command passed; a failure, timeout, or unavailable declaration must be disclosed "
    "and cannot be presented as a completed verification."
)
