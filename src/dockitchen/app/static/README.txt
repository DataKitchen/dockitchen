The app's static files: index.html (the shell), app.css, core.js and icons.js, and one file per page in pages/ and
per canvas addition in canvas/. The server serves this folder at /static/ and injects pages/*.css|js into the shell
(at <!--DK:PAGES-->) and canvas/*.css|js into the canvas page (at </head>), sorted by name.
