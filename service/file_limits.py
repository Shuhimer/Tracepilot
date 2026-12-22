FILE_LIMIT = 1024 ** 3
IO_CHUNK = 1024 ** 2
# Files above this size arrive in parts of it. 5 MiB is the smallest part that S3 accepts, and at
# 1 Mbit/s one part still finishes while a replaced web server closes.
UPLOAD_PART = 5 * 1024 ** 2
