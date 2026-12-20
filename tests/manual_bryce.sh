
PROJECT_DIR="/home/vlado/downloads/echonos/Curation Nº09 - Bryce Vine"

## upscale
ffmpeg -i "$PROJECT_DIR/4. Video/C9_V1_480P_001.mp4" -vf "scale=1280:720:flags=lanczos,setsar=1,format=yuv420p" -c:v h264_nvenc -cq 18 -preset p6 -movflags +faststart   -c:a copy "$PROJECT_DIR/upscaled_720p.mp4"

## cleanup
rm -rf socials.log project/bryce-vine
uv run socials init --account bryce-vine --season s01 --video "$PROJECT_DIR/upscaled_720p.mp4" --image "$PROJECT_DIR/bryce_vine-vine_city-upscaled-1_1.jpeg" --episodes auto --episode-duration 12 --aspect-ratio 16:9

## analyze and re-cut
uv run socials audio --account bryce-vine --season s01

## model
https://fal.ai/models/kling/v4/video-to-video/edit

## prompt#1
Transform @Video1 into a bold 2D cartoon illustration and retro Vice City screenprint poster matching the art style and color palette of @Image1. Strictly preserve the subject's exact facial identity, narrow jawline, head-to-body proportions, eye spacing, nose shape, and facial structure from @Video1—do not widen, round, or alter the face shape. Add the black Georgetown captain's hat with gold leaf embroidery on the brim and the thick-framed red-tinted sunglasses from @Image1 onto the subject, fitting them naturally to the exact head angle, perspective, and movement of @Video1 without distorting the skull or jaw width. Replace the subject's shirt in @Video1 with the colorful striped crochet cardigan (with bright blue, red, yellow, pink, and light blue knit patterns and blue trim) worn over a black t-shirt and gold chain from @Image1. Replace all real-world photography, realistic skin, fabric textures, and natural lighting with crisp hand-drawn comic-book ink linework, fine-to-medium black linework around the face (keeping bold thick outer contours only on the outer silhouette, hat, sunglasses, and clothing), hard-edged cel shading, and chalky risograph print grain. Saturate the entire scene into the neon Miami palette of @Image1: electric cyan, hot magenta-pink, sunshine yellow, pastel coral, and deep ink-black shadows. Follow the exact motion, camera movement, pose timing, and facial geometry of @Video1; redraw every frame as a graphic illustrated cartoon matching @Image1. No photorealism, live-action skin, camera grain, natural lighting, 3D rendering, glossy highlights, soft gradients, muted colors, wide or bloated face, distorted facial proportions, or original shirt from @Video1.

## prompt#2

Restyle @Video1 into the 2D retro Vice City screenprint and comic-book ink illustration style of @Image1 while preserving 100% of @Video1's exact composition, background, camera framing, motion, pose timing, and the subject's exact facial geometry, narrow jawline, eye spacing, and head-to-body proportions. Do not widen, round, or alter the face shape. Only make two wardrobe edits from @Image1: (1) replace the subject's shirt with the colorful striped crochet cardigan worn over a black t-shirt and gold chain from @Image1, and (2) add the black Georgetown captain's hat with gold leaf brim embroidery from @Image1, fitted naturally to the exact head angle and movement of @Video1. Keep all other elements, objects, and background from @Video1 completely unchanged—do not add sunglasses, text, turntables, or poster graphics from @Image1. Render the entire frame using crisp hand-drawn black ink linework (keeping linework fine around the face so the jawline does not widen), hard-edged cel shading, and subtle risograph print grain in the neon Miami palette of @Image1: electric cyan, hot magenta-pink, sunshine yellow, pastel coral, and deep ink-black shadows.
