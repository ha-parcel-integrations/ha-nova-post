# Third-party notices

## homeassistant-nova-poshta

- Project: https://github.com/krasnoukhov/homeassistant-nova-poshta
- Licence: MIT (full text below)

What this integration takes from it, rewritten rather than copied, in
`custom_components/nova_post/account/parcels.py`:

- the waybill-chain rules of its `_live` and `_numbers_to_us`: a redirect or
  return waybill named in `LinkedEWs` supersedes the waybill it continues, a
  redirect keeps the parcel's direction and a `CargoReturn` reverses it;
- the date formats Nova Post's Ukrainian API writes its local (Kyiv) times in;
- the field names of the by-phone list rows this integration reads.

None of its dependencies is used.

```
MIT License

Copyright (c) 2023 Dmitry Krasnoukhov

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
