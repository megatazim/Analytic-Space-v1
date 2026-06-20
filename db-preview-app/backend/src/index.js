import 'dotenv/config';
import express from 'express';
import cors from 'cors';
import zlib from 'zlib';
import tablesRouter from './routes/tables.js';

const app = express();
app.use(cors());
app.use(express.json());

// Lightweight gzip for JSON responses (the geojson endpoint can return large
// payloads for big tables). Avoids needing the `compression` package.
app.use((req, res, next) => {
  const acceptEncoding = req.headers['accept-encoding'] || '';
  if (!acceptEncoding.includes('gzip')) return next();

  const originalJson = res.json.bind(res);
  res.json = (body) => {
    const json = JSON.stringify(body);
    if (json.length < 1024) return originalJson(body);
    const gzipped = zlib.gzipSync(json);
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    res.setHeader('Content-Encoding', 'gzip');
    res.setHeader('Content-Length', gzipped.length);
    res.end(gzipped);
    return res;
  };
  next();
});

app.get('/api/health', (req, res) => res.json({ status: 'ok' }));
app.use('/api/tables', tablesRouter);

// Centralized error handler
app.use((err, req, res, next) => {
  console.error(err);
  res.status(err.status || 500).json({ error: err.message || 'Internal Server Error' });
});

const port = process.env.PORT || 3001;
app.listen(port, () => {
  console.log(`API server listening on http://localhost:${port}`);
});
