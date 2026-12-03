;; Pass through the scoped job as a model prompt and return the model's text.
;; Buffers start at offset zero. Both exports return the output length in bytes.
(module
  (memory (export "memory") 2 2)
  (func (export "prepare") (param i32) (result i32) local.get 0)
  (func (export "finish") (param i32) (result i32) local.get 0))
