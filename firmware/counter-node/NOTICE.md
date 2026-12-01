# Credit

The scale protocol in `lib/vsv3/` (framing, checksum, key agreement, the
`K1` derivation and the session handshake) is a C++ port of the logic in
[Chreece/HA-Vesync-BT](https://github.com/Chreece/HA-Vesync-BT), files
`protocol/frame.py`, `protocol/crypto.py` and `protocol/vsv3.py`, at commit
`0d22c3c`. The key-derivation test vector in `test/` is that project's.

HA-Vesync-BT is MIT licensed:

> MIT License
>
> Copyright (c) 2026 Chris Chreece
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

The same applies to `tools/scale-re/scale_vsv3.py`, the Python client the
protocol was first checked with.
