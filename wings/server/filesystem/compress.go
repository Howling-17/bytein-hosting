package filesystem

import (
	"context"
	"fmt"
	"io"
	iofs "io/fs"
	"math"
	"path"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"emperror.dev/errors"
	"github.com/klauspost/compress/zip"
	"github.com/mholt/archives"

	"github.com/pterodactyl/wings/internal/ufs"
	"github.com/pterodactyl/wings/server/filesystem/archiverext"
)

// maxArchiveEntries bounds how many entries (files and directories) a single
// archive extraction may contain, regardless of the server disk limit. It
// protects against inode/CPU/memory exhaustion from crafted archives.
const maxArchiveEntries = 10_000

// maxExtractedBytes bounds the total declared bytes a single extraction may
// materialize, independently of the server disk quota (including unlimited
// servers). It is a var so tests can shrink it without huge fixtures;
// production code never mutates it.
var maxExtractedBytes int64 = 10 << 30

// CompressFiles compresses all the files matching the given paths in the
// specified directory. This function also supports passing nested paths to only
// compress certain files and folders when working in a larger directory. This
// effectively creates a local backup, but rather than ignoring specific files
// and folders, it takes an allow-list of files and folders.
//
// All paths are relative to the dir that is passed in as the first argument,
// and the compressed file will be placed at that location named
// `archive-{date}.tar.gz`.
func (fs *Filesystem) CompressFiles(dir string, paths []string) (ufs.FileInfo, error) {
	a := &Archive{Filesystem: fs, BaseDirectory: dir, Files: paths}
	d := path.Join(
		dir,
		fmt.Sprintf("archive-%s.tar.gz", strings.ReplaceAll(time.Now().Format(time.RFC3339), ":", "")),
	)
	f, err := fs.unixFS.OpenFile(d, ufs.O_WRONLY|ufs.O_CREATE, 0o644)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	cw := ufs.NewCountedWriter(f)
	if err := a.Stream(context.Background(), cw); err != nil {
		return nil, err
	}
	if cw.BytesWritten() < 0 || !fs.unixFS.CanFit(cw.BytesWritten()) {
		_ = fs.unixFS.Remove(d)
		return nil, newFilesystemError(ErrCodeDiskSpace, nil)
	}
	fs.unixFS.Add(cw.BytesWritten())
	return f.Stat()
}

func (fs *Filesystem) archiverFileSystem(ctx context.Context, p string) (iofs.FS, io.Closer, error) {
	f, err := fs.unixFS.Open(p)
	if err != nil {
		return nil, nil, err
	}
	// Do not use defer to close `f`, it will likely be used later.

	format, _, err := archives.Identify(ctx, filepath.Base(p), f)
	if err != nil && !errors.Is(err, archives.NoMatch) {
		_ = f.Close()
		return nil, nil, err
	}

	// Reset the file reader.
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		_ = f.Close()
		return nil, nil, err
	}

	info, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return nil, nil, err
	}

	if format != nil {
		switch ff := format.(type) {
		case archives.Zip:
			// zip.Reader is more performant than ArchiveFS, because zip.Reader caches content information
			// and zip.Reader can open several content files concurrently because of io.ReaderAt requirement
			// while ArchiveFS can't.
			// zip.Reader doesn't suffer from issue #330 and #310 according to local test (but they should be fixed anyway)
			reader, err := zip.NewReader(f, info.Size())
			if err != nil {
				_ = f.Close()
				return nil, nil, err
			}
			return reader, f, nil
		case archives.Extraction:
			return &archives.ArchiveFS{Stream: io.NewSectionReader(f, 0, info.Size()), Format: ff, Context: ctx}, f, nil
		case archives.Compression:
			return archiverext.FileFS{File: f, Compression: ff}, f, nil
		}
	}
	_ = f.Close()
	return nil, nil, archives.NoMatch
}

// SpaceAvailableForDecompression looks through a given archive and determines
// if decompressing it would put the server over its allocated disk space limit.
func (fs *Filesystem) SpaceAvailableForDecompression(ctx context.Context, dir string, file string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	fsys, archive, err := fs.archiverFileSystem(ctx, filepath.Join(dir, file))
	if err != nil {
		if errors.Is(err, archives.NoMatch) {
			return newFilesystemError(ErrCodeUnknownArchive, err)
		}
		return err
	}
	defer archive.Close()

	hasDiskLimit := fs.MaxDisk() > 0
	var size atomic.Int64
	entries := 0
	var extractedBytes int64
	return iofs.WalkDir(fsys, ".", func(path string, d iofs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if err := ctx.Err(); err != nil {
			return err
		}

		// Count every archive entry (files and directories, ignored or not)
		// even without a disk limit: the entry cap is independent of quota.
		if path != "." {
			entries++
			if entries > maxArchiveEntries {
				return newFilesystemError(ErrCodeTooManyEntries, nil)
			}

			// Byte cap: only entries that will actually be written add
			// their declared size, so ignored entries cannot inflate it.
			// The prospective comparison runs before adding, so the
			// accumulator can never overflow past the cap.
			if err := fs.IsIgnored(filepath.Join(dir, path)); err == nil {
				info, err := d.Info()
				if err != nil {
					return err
				}
				if declared := info.Size(); declared > 0 {
					if declared > maxExtractedBytes-extractedBytes {
						return newFilesystemError(ErrCodeTooLarge, nil)
					}
					extractedBytes += declared
				}
			}
		}
		if !hasDiskLimit {
			return nil
		}

		select {
		case <-ctx.Done():
			// Stop walking if the context is canceled.
			return ctx.Err()
		default:
			info, err := d.Info()
			if err != nil {
				return err
			}
			fileSize := info.Size()
			if fileSize <= 0 {
				return nil
			}
			current := size.Load()
			if fileSize > math.MaxInt64-current {
				return newFilesystemError(ErrCodeDiskSpace, nil)
			}
			next := current + fileSize
			if !fs.unixFS.CanFit(next) {
				return newFilesystemError(ErrCodeDiskSpace, nil)
			}
			size.Store(next)
			return nil
		}
	})
}

// DecompressFile will decompress a file in a given directory by using the
// archiver tool to infer the file type and go from there. This will walk over
// all the files within the given archive and ensure that there is not a
// zip-slip attack being attempted by validating that the final path is within
// the server data directory.
func (fs *Filesystem) DecompressFile(ctx context.Context, dir string, file string) error {
	f, err := fs.unixFS.Open(filepath.Join(dir, file))
	if err != nil {
		return err
	}
	defer f.Close()

	// Identify the type of archive we are dealing with.
	format, input, err := archives.Identify(ctx, filepath.Base(file), f)
	if err != nil {
		if errors.Is(err, archives.NoMatch) {
			return newFilesystemError(ErrCodeUnknownArchive, err)
		}
		return err
	}

	return fs.extractStream(ctx, extractStreamOptions{
		FileName:  file,
		Directory: dir,
		Format:    format,
		Reader:    input,
	})
}

// ExtractStreamUnsafe .
func (fs *Filesystem) ExtractStreamUnsafe(ctx context.Context, dir string, r io.Reader) error {
	format, input, err := archives.Identify(ctx, "archive.tar.gz", r)
	if err != nil {
		if errors.Is(err, archives.NoMatch) {
			return newFilesystemError(ErrCodeUnknownArchive, err)
		}
		return err
	}
	return fs.extractStream(ctx, extractStreamOptions{
		Directory: dir,
		Format:    format,
		Reader:    input,
	})
}

type extractStreamOptions struct {
	// The directory to extract the archive to.
	Directory string
	// File name of the archive.
	FileName string
	// Format of the archive.
	Format archives.Format
	// Reader for the archive.
	Reader io.Reader
}

// contextReader fails reads once ctx is done, so a long single-entry copy
// can be interrupted mid-entry without changing Filesystem.Write's API.
type contextReader struct {
	ctx context.Context
	r   io.Reader
}

func (cr *contextReader) Read(p []byte) (int, error) {
	if err := cr.ctx.Err(); err != nil {
		return 0, err
	}
	return cr.r.Read(p)
}

func (fs *Filesystem) extractStream(ctx context.Context, opts extractStreamOptions) error {
	// See if it's a compressed archive, such as TAR or a ZIP
	ex, ok := opts.Format.(archives.Extractor)
	if !ok {
		// If not, check if it's a single-file compression, such as
		// .log.gz, .sql.gz, and so on
		de, ok := opts.Format.(archives.Decompressor)
		if !ok {
			return nil
		}

		// Strip the compression suffix
		p := filepath.Join(opts.Directory, strings.TrimSuffix(opts.FileName, opts.Format.Extension()))

		// Make sure it's not ignored
		if err := fs.IsIgnored(p); err != nil {
			return nil
		}

		reader, err := de.OpenReader(opts.Reader)
		if err != nil {
			return err
		}
		defer reader.Close()

		// Open the file for creation/writing
		f, err := fs.unixFS.OpenFile(p, ufs.O_WRONLY|ufs.O_CREATE, 0o644)
		if err != nil {
			return err
		}
		defer f.Close()

		// Read in 4 KB chunks
		buf := make([]byte, 4096)
		var extractedBytes int64
		for {
			if err := ctx.Err(); err != nil {
				return err
			}
			n, err := reader.Read(buf)
			if n > 0 {

				// Extracted-bytes cap before writing this chunk (the
				// quota check below stays untouched for finite limits).
				if int64(n) > maxExtractedBytes-extractedBytes {
					return newFilesystemError(ErrCodeTooLarge, nil)
				}

				// Check quota before writing the chunk
				if quotaErr := fs.HasSpaceFor(int64(n)); quotaErr != nil {
					return quotaErr
				}

				// Write the chunk
				if _, writeErr := f.Write(buf[:n]); writeErr != nil {
					return writeErr
				}

				// Add to quota
				fs.addDisk(int64(n))
				extractedBytes += int64(n)
			}

			if err != nil {
				// EOF are expected
				if err == io.EOF {
					break
				}

				// Return any other
				return err
			}
		}

		return nil
	}

	// Decompress and extract archive. The entry counter runs before
	// IsIgnored so ignored entries cannot evade the limit, and it is a
	// second line of defense if the archive changed after the pre-check.
	entries := 0
	var extractedBytes int64
	return ex.Extract(ctx, opts.Reader, func(ctx context.Context, f archives.FileInfo) error {
		if err := ctx.Err(); err != nil {
			return err
		}
		entries++
		if entries > maxArchiveEntries {
			return newFilesystemError(ErrCodeTooManyEntries, nil)
		}
		p := filepath.Join(opts.Directory, f.NameInArchive)
		// If it is ignored, just don't do anything with the entry and skip over it.
		if err := fs.IsIgnored(p); err != nil {
			return nil
		}
		// Create directories explicitly; an empty one has no file to create it
		// implicitly and would otherwise be dropped during extraction.
		if f.IsDir() {
			if err := fs.mkdirAll(p, 0o755); err != nil {
				return wrapError(err, opts.FileName)
			}
			return nil
		}
		// Prospective byte check before opening/truncating the destination:
		// declared sizes bound what Write will copy (LimitReader), so the
		// accumulator can never overflow past the cap.
		if f.Size() > maxExtractedBytes-extractedBytes {
			return newFilesystemError(ErrCodeTooLarge, nil)
		}
		extractedBytes += f.Size()
		r, err := f.Open()
		if err != nil {
			return err
		}
		defer r.Close()
		// Strip special mode bits from the archive entry: setuid, setgid
		// and sticky never need to be materialized by an extraction, while
		// normal permissions (including executable) are preserved.
		mode := f.Mode() &^ (ufs.ModeSetuid | ufs.ModeSetgid | ufs.ModeSticky)
		if err := fs.Write(p, &contextReader{ctx: ctx, r: r}, f.Size(), mode); err != nil {
			if ctxErr := ctx.Err(); ctxErr != nil {
				return ctxErr
			}
			return wrapError(err, opts.FileName)
		}
		// Update the file modification time to the one set in the archive.
		if err := fs.Chtimes(p, f.ModTime(), f.ModTime()); err != nil {
			return wrapError(err, opts.FileName)
		}
		return nil
	})
}
