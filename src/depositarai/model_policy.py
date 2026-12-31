"""Pinned model identities and fixed request policy for the current product."""

OLLAMA_BASE_URL = "http://127.0.0.1:11435"
# Ollama tag for the subject check trained to recognize dataset requests.
# ac8 is the number of a goal in our training plan, r16 the rank of the
# adapter, and q4-k-m the 4-bit format. Installed sites use this name.
SCOPE_MODEL = "ministral-3:ac8-r16-q4-k-m"
SCOPE_MODEL_DIGEST = (
    "2bd1edd5e3312f8f7de0bba1ab4ddf5ca60e90b8e9c5122c45f31f1f82fd252d"
)
SCOPE_WEIGHTS_DIGEST = (
    "d98cbb86f1f4de79201085a29dbd1ffd80d3eeb8e455dbc6d29c8a6098c01c5e"
)
# The public file, at the commit of its version 1
SCOPE_WEIGHTS_URL = (
    "https://huggingface.co/threemonth03/"
    "depositarai-request-filter-ministral-3-8b/resolve/"
    "d7d96cf70a76c1312cebf9da6042371898a5d677/"
    "depositarai-request-filter-ministral-3-8b-Q4_K_M.gguf"
)
SCOPE_NUM_CTX = 4_096
SCOPE_NUM_PREDICT = 64
SCOPE_DEADLINE_SECONDS = 90.0
# The local answer model plans searches, translates and writes summaries.
ANSWER_MODEL = "gpt-oss:20b"
ANSWER_MODEL_DIGEST = (
    "17052f91a42e97930aa6e28a6c6c06a983e6a58dbb00434885a0cf5313e376f7"
)
# With models.question, this small model plans the searches instead. We trained
# it for the prompt in turn/prompts.py, so test it again before that changes.
# Another file needs another name, because a site keeps the files of this one.
QUESTION_MODEL = "bolt-e4b:question-v1-q4-k-m"
QUESTION_MODEL_DIGEST = (
    "68c5417779275cdefca5de9a4b87c6bada9214a4fe0fc4a182736d75a9bf36e8"
)
QUESTION_WEIGHTS_DIGEST = (
    "1efd259690589bb2ec0c90e7916d624698ec5f04dfd1e8b39d8385c34e88619f"
)
QUESTION_WEIGHTS_URL = (
    "https://huggingface.co/threemonth03/"
    "depositarai-question-reader-nemotron-3.5-bolt-e4b/resolve/"
    "b156517304cf88b35fd245d953468554120d0dbb/"
    "depositarai-question-reader-nemotron-3.5-bolt-e4b-Q4_K_M.gguf"
)
MAX_REQUEST_BYTES = 96 * 1024
