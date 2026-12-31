# Plugin icons

How to make the icon in `assets/` of a policy, collector or cataloger. The website shows it at about 40px on a dark card (`#141a28`), in its lists and on the plugin's page. Probe icons aren't on the website and have their own rules, in [PROBE-PLAYBOOK-AI.md](../.ai-implementation/PROBE-PLAYBOOK-AI.md).

**Look for a namesake first.** A policy, a collector and a cataloger with the same name share one icon, so copy the file when there is one: `cp policies/terraform/assets/terraform.svg collectors/terraform/assets/`. When you change such an icon, change all of them. A plugin about one part of a product takes the product's icon too: the Argo CD deployment gate has the Argo CD logo.

Otherwise there are two kinds:

- **Logo:** the plugin is about one product or language, such as Terraform, Claude or Python. Use its logo in one color.
- **Picture:** the plugin is about anything else, such as secrets, testing or tickets. Draw a small flat picture of one object. A plugin that works with several products is this kind too: the ticket policy isn't about Jira.

## Setup

```bash
python3 -m venv .venv && .venv/bin/pip install resvg-py
.venv/bin/python scripts/validate_plugin_icons.py collectors/<name>/assets/<name>.svg
.venv/bin/python scripts/plugin_icon_sheet.py <name>
```

The first script checks colors, contrast, size and position, and that namesakes share an icon. It doesn't check line thickness or how many colors you use, so look at the icon too. `earthly +lint` runs it on every icon.

The second script draws a sheet and prints where it saved the page and the PNG (`-o` picks the place):

- Without a name, it shows every icon. Start with this one.
- With a name, it shows that icon large, and at 40px next to the other collectors, catalogers, or policies of its category. The icon has to exist, and the category comes from `lunar-policy.yml`.

The PNG is twice the real size, so an icon that is only just readable there is too detailed.

## Make a logo

1. Get the shape from [simple-icons](https://github.com/simple-icons/simple-icons): `curl -fsSL "https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/<slug>.svg"`. The slug is their name for the brand, not the plugin's: Kafka is `apachekafka`. They're listed in [slugs.md](https://github.com/simple-icons/simple-icons/blob/develop/slugs.md). If the brand isn't there, take the logo from the product's own repo or website, never from an icon site.
2. Remove `<title>` and `role="img"`. Put `fill="#rrggbb"` on every shape: a shape without a fill is black, and can't be seen.
3. Use the brand's own color, the `hex` in simple-icons' [data](https://github.com/simple-icons/simple-icons/blob/develop/data/simple-icons.json). It needs 3:1 contrast on the card, so lighten a dark one and keep the hue: Kubernetes is `#326ce5`, and its icon is `#4f86f0`. A black logo becomes `#f5f5f5`, unless people know the brand by another color: Rust is orange.
4. If the shape leaves a lot of room in its `viewBox`, tighten the `viewBox` until the longer side nearly fills it.
5. If the logo has several colors, give every part the main color, and leave a gap of card where two parts meet. The icons of `syft` and `grype` are made this way.

Keep the shape as it is. Don't redraw, outline or decorate a logo, and don't add a badge for what the plugin does with the product.

## Make a picture

Draw it yourself from simple shapes. Don't copy or trace icons from Flaticon, the Noun Project or an image search: this repo is public under the MPL-2.0, and most of those licenses don't allow that.

1. **Look at all the icons first:** `.venv/bin/python scripts/plugin_icon_sheet.py`.
2. **Pick the object.** One thing people can point at: a key for secrets, an hourglass for end-of-life runtimes, a life ring for disaster recovery. Say the name of the plugin to yourself, and take the first object that comes to mind. If the plugin is about an idea, picture what goes wrong without it, or what somebody holds in their hand when it goes right.
   Reuse another plugin's object only when yours is about the very same thing, and add a badge: a dependency is a red box, so the dependency scan is the red box with a magnifier. Otherwise your plugin gets its own object, even in the same field: tags that say who pays for a cloud resource are a price tag, not the infrastructure cloud with a badge.
3. **Start from the [kit](#kit-of-parts)** when it has your object, and change it until it says what your plugin is about. A plain window or document says nothing.
4. **Draw** on the grid and with the palette below. Three to eight shapes are plenty, and one is fine when it says enough, like the key.
5. **Check and look.** Run both scripts, open the PNG, and go through the [questions](#before-you-finish).

### Grid

- `viewBox="0 0 48 48"`, transparent background, no `width` or `height`.
- The longer side is 42 to 47 units and the drawing sits in the middle, so all icons look the same size.
- Lines are 2.6 units or thicker, and gaps are 1.5 or wider. Thinner ones are gone at 40px. `scale()` shrinks lines too, so make them thicker when you scale a part down.
- Corners are a little round: `rx` 2 to 4, `stroke-linecap="round"`.
- Plain shapes with a `fill` or a `stroke`. No gradients, opacity, filters, text or embedded images, and under 4,000 bytes.

### Palette

| Role | Color | Its darker shade | Use |
|------|-------|------------------|-----|
| Ink | `#141a28` | | Details, cut-outs and the gap between two colors. It's the color of the card, so it looks like a hole. |
| White | `#f0f2f5` | `#ccd0da` | Paper, screens, glass, metal, marks on blue, green and red |
| Amber | `#ffcc33` | `#cc9900` | Things you hold: keys, tickets, folders, magnifiers |
| Blue | `#0099bb` | `#007390` | Structure: windows, cloud, servers, shields |
| Green | `#00aa77` | `#007d58` | Good: a check, a pass, "on" |
| Red | `#ff6465` | `#d1444c` | Attention: a bug, an alert, an error. Also dependencies. |

Use one to three colors, not counting ink, white and the darker shades. One of them covers most of the icon. A single color is fine: don't add a part only to get a second one.

### Which colors may touch

Blue, green and red are equally bright, and so are white and amber. Side by side they blur into one shape at 40px, however different the hues look up close.

| | White | Amber | Blue | Green | Red |
|---|---|---|---|---|---|
| **White** | | no | yes | yes | yes |
| **Amber** | no | | yes | yes | yes |
| **Blue** | yes | yes | | no | no |
| **Green** | yes | yes | no | | no |
| **Red** | yes | yes | no | no | |

- Where the table says no, leave 1.5 units of ink between the two. The easy way is a second copy of the front shape underneath it, in ink and 2 to 3 units larger, or `stroke="#141a28" stroke-width="3"` on the front shape.
- Ink touches everything.
- A darker shade goes next to its own color, for a side in shadow or a stripe. Don't use it as a color of its own.

The check measures this: neighbors need 1.8:1 contrast.

## Kit of parts

Each part fills the grid by itself and passes the check. Paste it between `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">` and `</svg>`. For more examples, open the icons of the other plugins.

**Window: code, an app, a scan report**

```svg
<rect x="2" y="4" width="44" height="40" rx="4" fill="#f0f2f5"/>
<path fill="#0099bb" d="M2 14v-6a4 4 0 0 1 4-4h36a4 4 0 0 1 4 4v6z"/>
<circle cx="8" cy="9" r="1.8" fill="#f0f2f5"/>
<circle cx="14" cy="9" r="1.8" fill="#f0f2f5"/>
<path fill="none" stroke="#141a28" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" d="M9 21h13M27 21h12M9 28h22M9 36h14"/>
```

**Document: anything written down**

```svg
<path fill="#f0f2f5" d="M7 5a4 4 0 0 1 4-4h19l11 11v31a4 4 0 0 1-4 4H11a4 4 0 0 1-4-4z"/>
<path fill="#ccd0da" d="M30 1l11 11h-9a2 2 0 0 1-2-2z"/>
<path fill="none" stroke="#141a28" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" d="M14 14h9M14 21.5h20M14 29h20M14 36.5h13"/>
```

**Clipboard: a list to go through**

```svg
<rect x="4" y="5" width="40" height="42" rx="5" fill="#0099bb"/>
<rect x="9" y="11" width="30" height="31" rx="2" fill="#f0f2f5"/>
<rect x="15" y="1" width="18" height="9" rx="3.5" fill="#f0f2f5"/>
<circle cx="24" cy="5.5" r="1.8" fill="#0099bb"/>
<rect x="13" y="16" width="6" height="6" rx="1" fill="#ff6465"/>
<rect x="13" y="24" width="6" height="6" rx="1" fill="#00aa77"/>
<rect x="13" y="32" width="6" height="6" rx="1" fill="#0099bb"/>
<path fill="none" stroke="#141a28" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" d="M24 19h10M24 27h10M24 35h7"/>
```

**Folder: files in a repo**

```svg
<path fill="#cc9900" d="M2 10a4 4 0 0 1 4-4h11l5 5h20a4 4 0 0 1 4 4v24H2z"/>
<path fill="#ffcc33" stroke="#141a28" stroke-width="3" stroke-linejoin="round" d="M2 21a4 4 0 0 1 4-4h36a4 4 0 0 1 4 4v18a4 4 0 0 1-4 4H6a4 4 0 0 1-4-4z"/>
```

**Box: a package or dependency**

```svg
<path fill="#ff6465" d="M4 13l20 8.5v24L4 37z"/>
<path fill="#d1444c" d="M44 13l-20 8.5v24L44 37z"/>
<path fill="#ffcc33" d="M24 1.5L44 10l-20 8.5L4 10z"/>
```

**Shipping container**

```svg
<rect x="1" y="9" width="46" height="30" rx="3" fill="#0099bb"/>
<path fill="none" stroke="#007390" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" d="M9 15v18M16.5 15v18M24 15v18M31.5 15v18M39 15v18"/>
```

**Cloud: infrastructure**

```svg
<path fill="#0099bb" d="M12 40A10.3 10.3 0 0 1 10.5 19.5 13.8 13.8 0 0 1 36 16.8 11.7 11.7 0 0 1 35.3 40z"/>
```

**Servers: machines, a runtime**

```svg
<rect x="3" y="3" width="42" height="12.5" rx="3" fill="#0099bb"/>
<rect x="3" y="17.8" width="42" height="12.5" rx="3" fill="#0099bb"/>
<rect x="3" y="32.5" width="42" height="12.5" rx="3" fill="#0099bb"/>
<circle cx="10.5" cy="9.2" r="2.2" fill="#ffcc33"/>
<circle cx="10.5" cy="24" r="2.2" fill="#ffcc33"/>
<circle cx="10.5" cy="38.8" r="2.2" fill="#ffcc33"/>
<path fill="none" stroke="#f0f2f5" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" d="M20 9.2h17M20 24h17M20 38.8h17"/>
```

**Database**

```svg
<path fill="#0099bb" d="M5 9c0-4 8.5-7 19-7s19 3 19 7v30c0 4-8.5 7-19 7S5 43 5 39z"/>
<path fill="#f0f2f5" d="M24 5.5c7.5 0 14 1.7 14 4s-6.5 4-14 4-14-1.7-14-4 6.5-4 14-4z"/>
<path fill="none" stroke="#141a28" stroke-width="2.6" stroke-linecap="butt" stroke-linejoin="round" d="M3 18.5c0 5 9 8.5 21 8.5s21-3.5 21-8.5M3 29c0 5 9 8.5 21 8.5s21-3.5 21-8.5"/>
```

**Shield: protection**

```svg
<path fill="#0099bb" d="M24 1.5l19 6.8v14C43 34 35.5 42.5 24 46.5 12.5 42.5 5 34 5 22.3v-14z"/>
<path fill="#007390" d="M24 1.5l19 6.8v14C43 34 35.5 42.5 24 46.5z"/>
<path fill="none" stroke="#f0f2f5" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" d="M15 24l6.5 6.5L33.5 17"/>
```

**Lock: access**

```svg
<path fill="none" stroke="#f0f2f5" stroke-width="5.5" stroke-linecap="butt" stroke-linejoin="round" d="M14 19.5V15a10 10 0 0 1 20 0v4.5"/>
<rect x="6" y="21" width="36" height="26" rx="4" fill="#ffcc33"/>
<circle cx="24" cy="32" r="3.8" fill="#141a28"/>
<path fill="none" stroke="#141a28" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round" d="M24 33v6"/>
```

**Gear: automation, settings**

```svg
<path fill="#0099bb" d="M19.9 7.5 20.2 1.3 27.8 1.3 28.1 7.5 32.8 9.4 37.4 5.3 42.7 10.6 38.6 15.2 40.5 19.9 46.7 20.2 46.7 27.8 40.5 28.1 38.6 32.8 42.7 37.4 37.4 42.7 32.8 38.6 28.1 40.5 27.8 46.7 20.2 46.7 19.9 40.5 15.2 38.6 10.6 42.7 5.3 37.4 9.4 32.8 7.5 28.1 1.3 27.8 1.3 20.2 7.5 19.9 9.4 15.2 5.3 10.6 10.6 5.3 15.2 9.4z"/>
<circle cx="24" cy="24" r="7.5" fill="#141a28"/>
```

**Person: an owner, a reviewer**

```svg
<circle cx="24" cy="13" r="11" fill="#f0f2f5"/>
<path fill="#0099bb" d="M3 46.5C3 34 12 27 24 27s21 7 21 19.5z"/>
```

**Calendar: a schedule, a cycle**

```svg
<rect x="3" y="6" width="42" height="40" rx="4" fill="#f0f2f5"/>
<path fill="#ff6465" d="M3 18v-8a4 4 0 0 1 4-4h34a4 4 0 0 1 4 4v8z"/>
<path fill="none" stroke="#f0f2f5" stroke-width="4" stroke-linecap="round" stroke-linejoin="round" d="M14 3.5v7M34 3.5v7"/>
<rect x="10" y="23" width="6" height="6" rx="1" fill="#141a28"/>
<rect x="21" y="23" width="6" height="6" rx="1" fill="#141a28"/>
<rect x="10" y="34" width="6" height="6" rx="1" fill="#141a28"/>
<rect x="21" y="34" width="6" height="6" rx="1" fill="#141a28"/>
<rect x="32" y="23" width="6" height="6" rx="1" fill="#141a28"/>
```

### Badges

A badge in the bottom right corner says what happens to the object. One per icon. If none of these fits, make one the same way: a disc of ink that ends at 48 or just past it, and on it one shape that leaves 2 to 3 units of the ink around it. Green is for something good, red for something to act on, white or amber for everything else.

1. Paste the badge after the object. Its first shape is ink, which keeps the two apart.
2. Move the object up and to the left, until its left and top edges are 1 to 3 units from the edge of the grid. The cloud starts at 2,10, so it becomes `<g transform="translate(0 -8)">...</g>`, and the document, at 7,1, takes `translate(-5 0)`.
3. Shorten or drop details that the badge cuts in half.

**Magnifier: a scan**

```svg
<path fill="none" stroke="#141a28" stroke-width="9.5" stroke-linecap="round" stroke-linejoin="round" d="M38.5 38.5l4.5 4.5"/>
<circle cx="32" cy="32" r="13.5" fill="#141a28"/>
<path fill="none" stroke="#ffcc33" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" d="M39 39l4.3 4.3"/>
<circle cx="32" cy="32" r="9" fill="none" stroke="#ffcc33" stroke-width="4"/>
```

**Check: done, up to date**

```svg
<circle cx="36" cy="36" r="12" fill="#141a28"/>
<circle cx="36" cy="36" r="10" fill="#00aa77"/>
<path fill="none" stroke="#f0f2f5" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" d="M31.5 36.3l3.2 3.2 6-6.6"/>
```

**Clock: a deadline, an age**

```svg
<circle cx="35.5" cy="35.5" r="12.5" fill="#141a28"/>
<circle cx="35.5" cy="35.5" r="10.5" fill="#f0f2f5"/>
<path fill="none" stroke="#141a28" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" d="M35.5 29.5v6.3l4.2 2.6"/>
```

**Arrows: happens by itself**

```svg
<circle cx="34" cy="34" r="15" fill="#141a28"/>
<path fill="none" stroke="#00aa77" stroke-width="4.4" stroke-linecap="butt" stroke-linejoin="round" d="M24.5 32.3A9.6 9.6 0 0 1 41.8 28.4"/>
<path fill="#00aa77" d="M44.3 23.7L37.3 30.7L45.6 32z"/>
<path fill="none" stroke="#00aa77" stroke-width="4.4" stroke-linecap="butt" stroke-linejoin="round" d="M43.5 35.7A9.6 9.6 0 0 1 26.2 39.6"/>
<path fill="#00aa77" d="M23.7 44.3L30.7 37.3L22.4 36z"/>
```

**Pause: on hold, an exception**

```svg
<circle cx="35.5" cy="35.5" r="12.5" fill="#141a28"/>
<circle cx="35.5" cy="35.5" r="10.5" fill="#ffcc33"/>
<path fill="none" stroke="#141a28" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round" d="M32.3 31.5v8M38.7 31.5v8"/>
```

**Undo: can be rolled back**

```svg
<circle cx="34" cy="34" r="15" fill="#141a28"/>
<path fill="none" stroke="#ffcc33" stroke-width="4.4" stroke-linecap="round" d="M29.5 41.8A9 9 0 1 0 26.4 29.2"/>
<path fill="#ffcc33" stroke="#ffcc33" stroke-width="1" stroke-linejoin="round" d="M21.8 26.4L30.9 32.1L21.9 36.4z"/>
```

**Ring: a share, coverage**

```svg
<circle cx="36" cy="36" r="13.2" fill="#141a28"/>
<circle cx="36" cy="36" r="8.3" fill="none" stroke="#f0f2f5" stroke-width="5.2"/>
<path fill="none" stroke="#00aa77" stroke-width="5.2" stroke-linecap="butt" stroke-linejoin="round" d="M36 27.7A8.3 8.3 0 1 1 27.8 37.6"/>
```

## Before you finish

Look at the PNG, not only at the check:

- Would someone who doesn't know the plugin name the object at 40px?
- Can you tell it from its neighbors on the sheet?
- Does it look as large and as heavy as they do?
- Is there anything you could leave out?

If one answer is no, change the object before you polish the drawing.
