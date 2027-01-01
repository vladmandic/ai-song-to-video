/** Nerd Font icon glyphs (https://www.nerdfonts.com/).
 *
 *  The app loads two patched fonts with the icon library baked in:
 *  "Ubuntu Nerd Font" (normal text) and "IBM Plex Mono Nerd Font" (mono).
 *  Both contain the full Material Design Icons set in the Nerd Fonts
 *  Private Use Area, so a plain codepoint renders the icon in whatever
 *  font is already in use — no extra classes or CSS needed.
 *
 *  Codepoints below are taken from the nerd-fonts `glyphnames.json`
 *  (v3.x, `md-*` entries) and are kept as literal characters so they can
 *  be used directly in JSX. Use <NfIcon> for accessibility when the icon
 *  is the only content of a control.
 */

export const Ico = {
  account: "\u{f0004}", // nf-md-account
  book: "\u{f00ba}", // nf-md-book
  check: "\u{f012c}", // nf-md-check
  checkCircle: "\u{f05e0}", // nf-md-check_circle
  chevronDown: "\u{f0140}", // nf-md-chevron_down
  chevronRight: "\u{f0142}", // nf-md-chevron_right
  chevronUp: "\u{f0143}", // nf-md-chevron_up
  clipboard: "\u{f0147}", // nf-md-clipboard
  copy: "\u{f018f}", // nf-md-content_copy
  expandHorizontal: "\u{f084e}", // nf-md-arrow_expand_horizontal
  expandVertical: "\u{f084f}", // nf-md-arrow_expand_vertical
  close: "\u{f0156}", // nf-md-close
  closeCircle: "\u{f0159}", // nf-md-close_circle
  cog: "\u{f0493}", // nf-md-cog
  cogs: "\u{f08d6}", // nf-md-cogs
  download: "\u{f01da}", // nf-md-download
  eye: "\u{f0208}", // nf-md-eye
  eyeOff: "\u{f0209}", // nf-md-eye_off
  file: "\u{f0214}", // nf-md-file
  fileImage: "\u{f021f}", // nf-md-file_image
  fileVideo: "\u{f022b}", // nf-md-file_video
  film: "\u{f022f}", // nf-md-film
  folder: "\u{f024b}", // nf-md-folder
  fullscreen: "\u{f0293}", // nf-md-fullscreen
  history: "\u{f02da}", // nf-md-history
  home: "\u{f02dc}", // nf-md-home
  image: "\u{f02e9}", // nf-md-image
  key: "\u{f0306}", // nf-md-key
  imageOutline: "\u{f042a}", // nf-md-image_outline
  magnify: "\u{f0349}", // nf-md-magnify
  network: "\u{f0318}", // nf-md-lan_connect
  microphone: "\u{f036c}", // nf-md-microphone
  music: "\u{f075a}", // nf-md-music
  note: "\u{f039a}", // nf-md-note
  pause: "\u{f03e4}", // nf-md-pause
  pencil: "\u{f03eb}", // nf-md-pencil
  play: "\u{f040a}", // nf-md-play
  plus: "\u{f0415}", // nf-md-plus
  refresh: "\u{f0450}", // nf-md-refresh
  redo: "\u{f044e}", // nf-md-redo
  robot: "\u{f06a9}", // nf-md-robot
  sparkles: "\u{f0461}", // nf-md-sparkles
  star: "\u{f04ce}", // nf-md-star
  stop: "\u{f04db}", // nf-md-stop (filled square; codepoint verified against the MDI webfont CSS + the bundled font)
  sync: "\u{f04e6}", // nf-md-sync
  text: "\u{f09a8}", // nf-md-text
  theme: "\u{f050e}", // nf-md-theme_light_dark
  sun: "\u{f0599}", // nf-md-weather_sunny
  moon: "\u{f0594}", // nf-md-weather_night
  trash: "\u{f0a79}", // nf-md-trash_can
  undo: "\u{f054c}", // nf-md-undo
  upload: "\u{f0552}", // nf-md-upload
  video: "\u{f0567}", // nf-md-video
  water: "\u{f042c}", // nf-md-water
  wave: "\u{f0f2e}", // nf-md-wave
} as const;

export type IcoName = keyof typeof Ico;
/** The glyph values themselves (Ico.music etc.), for props that take an icon. */
export type IcoGlyph = (typeof Ico)[IcoName];