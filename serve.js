const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = 8081;

const server = http.createServer((req, res) => {
    // CORS Headers
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('Access-Control-Allow-Methods', 'GET, HEAD, OPTIONS');
    res.setHeader('Access-Control-Allow-Headers', 'Range, If-Range, If-None-Match, Content-Type');
    res.setHeader('Access-Control-Expose-Headers', 'Content-Length, Content-Range, Accept-Ranges, ETag');

    if (req.method === 'OPTIONS') {
        res.statusCode = 200;
        res.end();
        return;
    }

    const requestPath = req.url.split('?')[0];
    let filePath = path.join(__dirname, requestPath);
    if (requestPath === '/') {
        filePath = path.join(__dirname, 'docs/index.html');
    } else if (requestPath === '/viewer') {
        filePath = path.join(__dirname, 'viewer_uk_canada/index.html');
    }

    if (fs.existsSync(filePath) && fs.statSync(filePath).isDirectory()) {
        filePath = path.join(filePath, 'index.html');
    }

    if (!fs.existsSync(filePath)) {
        res.statusCode = 404;
        res.end('Not Found');
        return;
    }

    const stat = fs.statSync(filePath);
    const fileSize = stat.size;
    const etag = `"${fileSize}-${Math.trunc(stat.mtimeMs)}"`;
    const range = req.headers.range;

    if (range) {
        const ifRange = req.headers['if-range'];
        if (ifRange && ifRange !== etag) {
            // Resource changed; ignore the range and send full content.
            res.statusCode = 200;
            res.setHeader('Content-Length', fileSize);
            res.setHeader('Accept-Ranges', 'bytes');
            res.setHeader('ETag', etag);
            if (filePath.endsWith('.js')) res.setHeader('Content-Type', 'application/javascript');
            else if (filePath.endsWith('.css')) res.setHeader('Content-Type', 'text/css');
            else if (filePath.endsWith('.html')) res.setHeader('Content-Type', 'text/html');
            else res.setHeader('Content-Type', 'application/octet-stream');

            fs.createReadStream(filePath).pipe(res);
            return;
        }

        const parts = range.replace(/bytes=/, "").split("-");
        let start = parts[0] ? parseInt(parts[0], 10) : NaN;
        let end = parts[1] ? parseInt(parts[1], 10) : fileSize - 1;

        if (Number.isNaN(start)) {
            if (!Number.isNaN(end)) {
                // Suffix range: bytes=-N (last N bytes)
                const suffixLength = Math.min(end, fileSize);
                start = Math.max(fileSize - suffixLength, 0);
                end = fileSize - 1;
            } else {
                res.statusCode = 416;
                res.setHeader('Content-Range', `bytes */${fileSize}`);
                res.end();
                return;
            }
        }

        if (Number.isNaN(end) || end >= fileSize) end = fileSize - 1;
        if (end < start) {
            res.statusCode = 416;
            res.setHeader('Content-Range', `bytes */${fileSize}`);
            res.end();
            return;
        }

        if (start >= fileSize) {
            res.statusCode = 416;
            res.setHeader('Content-Range', `bytes */${fileSize}`);
            res.end();
            return;
        }

        const chunksize = (end - start) + 1;
        const file = fs.createReadStream(filePath, {start, end});
        
        res.statusCode = 206;
        res.setHeader('Content-Range', `bytes ${start}-${end}/${fileSize}`);
        res.setHeader('Accept-Ranges', 'bytes');
        res.setHeader('Content-Length', chunksize);
        res.setHeader('ETag', etag);
        res.setHeader('Content-Type', filePath.endsWith('.pmtiles') ? 'application/octet-stream' : 'text/html');
        
        file.pipe(res);
    } else {
        res.statusCode = 200;
        res.setHeader('Content-Length', fileSize);
        res.setHeader('Accept-Ranges', 'bytes');
        res.setHeader('ETag', etag);
        
        // Basic MIME types
        if      (filePath.endsWith('.js'))       res.setHeader('Content-Type', 'application/javascript');
        else if (filePath.endsWith('.css'))      res.setHeader('Content-Type', 'text/css');
        else if (filePath.endsWith('.html'))     res.setHeader('Content-Type', 'text/html');
        else if (filePath.endsWith('.json'))     res.setHeader('Content-Type', 'application/json');
        else if (filePath.endsWith('.geojson'))  res.setHeader('Content-Type', 'application/geo+json');
        else if (filePath.endsWith('.png'))      res.setHeader('Content-Type', 'image/png');
        else if (filePath.endsWith('.jpg') || filePath.endsWith('.jpeg')) res.setHeader('Content-Type', 'image/jpeg');
        else if (filePath.endsWith('.svg'))      res.setHeader('Content-Type', 'image/svg+xml');
        else if (filePath.endsWith('.pmtiles'))  res.setHeader('Content-Type', 'application/octet-stream');
        else                                     res.setHeader('Content-Type', 'application/octet-stream');

        fs.createReadStream(filePath).pipe(res);
    }
});

server.listen(PORT, () => {
    console.log(`Node Server running at http://localhost:${PORT}`);
    console.log(`Viewer: http://localhost:${PORT}/viewer/index.html`);
});
