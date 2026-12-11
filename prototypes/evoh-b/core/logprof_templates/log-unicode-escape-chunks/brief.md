## Observed Behavior
The chat-archive consumer reads JSON frames from a TCP stream with `JsonReader` (over an `InputStreamReader`). Since it was rebuilt against this revision of Gson, some frames fail to decode and others decode to text whose checksum does not match, so the batch is marked FAILED. The producer and the frames did not change; the same frames decode correctly when read from a file.

## Evidence in the Repository
- `logs/archive-consumer.log`: the complete log of the failed batch (several thousand lines, including stack traces).

## Expected Behavior
Decoding must not depend on how the underlying `Reader` splits its input. Find the defect in Gson that explains the failed batch and fix it.
