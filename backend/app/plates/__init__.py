"""Number-plate reading: detect, gate, OCR, normalise and vote (docs/05 s3).

WHY: one place for everything that turns a vehicle crop into a plate string or an honest "unreadable".
If plate reading fails, rules and alerts keep working; events are simply shown without a plate.
"""
