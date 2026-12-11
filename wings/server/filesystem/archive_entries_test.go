package filesystem

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/mholt/archives"

	"github.com/pterodactyl/wings/config"
)

// zipConEntradas genera un ZIP en memoria con n archivos pequeños
// (f00001.txt, ...) y los directorios extra indicados al final.
func zipConEntradas(t *testing.T, n int, dirs ...string) []byte {
	t.Helper()

	buf := new(bytes.Buffer)
	zw := zip.NewWriter(buf)
	for i := 1; i <= n; i++ {
		w, err := zw.Create(fmt.Sprintf("f%05d.txt", i))
		if err != nil {
			t.Fatalf("crear entrada zip %d: %v", i, err)
		}
		if _, err := w.Write([]byte("x")); err != nil {
			t.Fatalf("escribir entrada zip %d: %v", i, err)
		}
	}
	for _, d := range dirs {
		hdr := &zip.FileHeader{Name: d + "/", Method: zip.Store}
		if _, err := zw.CreateHeader(hdr); err != nil {
			t.Fatalf("crear directorio zip %s: %v", d, err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatalf("cerrar zip: %v", err)
	}
	return buf.Bytes()
}

// tarGzConEntradas genera un TAR.GZ en memoria con n archivos pequeños.
func tarGzConEntradas(t *testing.T, n int) []byte {
	t.Helper()

	buf := new(bytes.Buffer)
	gw := gzip.NewWriter(buf)
	tw := tar.NewWriter(gw)
	for i := 1; i <= n; i++ {
		hdr := &tar.Header{
			Name: fmt.Sprintf("f%05d.txt", i),
			Mode: 0o644,
			Size: 1,
		}
		if err := tw.WriteHeader(hdr); err != nil {
			t.Fatalf("crear entrada tar %d: %v", i, err)
		}
		if _, err := tw.Write([]byte("x")); err != nil {
			t.Fatalf("escribir entrada tar %d: %v", i, err)
		}
	}
	if err := tw.Close(); err != nil {
		t.Fatalf("cerrar tar: %v", err)
	}
	if err := gw.Close(); err != nil {
		t.Fatalf("cerrar gzip: %v", err)
	}
	return buf.Bytes()
}

func newFsConDenylist(t *testing.T, denylist []string) (*Filesystem, *rootFs) {
	t.Helper()

	config.Set(&config.Configuration{
		AuthenticationToken: "abc",
		System: config.SystemConfiguration{
			RootDirectory:     "/server",
			DiskCheckInterval: 150,
		},
	})

	tmpDir, err := os.MkdirTemp(os.TempDir(), "pterodactyl")
	if err != nil {
		t.Fatalf("crear tmp: %v", err)
	}
	rfs := &rootFs{root: tmpDir}
	p := filepath.Join(tmpDir, "server")
	if err := os.Mkdir(p, 0o755); err != nil {
		t.Fatalf("crear root del server: %v", err)
	}
	fs, err := New(p, 0, denylist)
	if err != nil {
		t.Fatalf("crear filesystem: %v", err)
	}
	fs.isTest = true
	if err := fs.TruncateRootDirectory(); err != nil {
		t.Fatalf("truncate: %v", err)
	}
	return fs, rfs
}

func TestArchiveEntriesZipExactlyAtLimitAllowed(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := zipConEntradas(t, maxArchiveEntries)
	if err := rfs.CreateServerFile("./test.zip", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("10000 entradas deben pasar el pre-chequeo: %v", err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("10000 entradas deben extraer: %v", err)
	}
	if _, err := rfs.StatServerFile("f10000.txt"); err != nil {
		t.Fatalf("falta la ultima entrada en el limite: %v", err)
	}
}

func TestArchiveEntriesZipOverLimitRejectedPrecheck(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	// NewFs crea el filesystem sin limite de disco (MaxDisk == 0).
	if fs.MaxDisk() != 0 {
		t.Fatalf("se esperaba MaxDisk ilimitado en el fixture, es %d", fs.MaxDisk())
	}

	content := zipConEntradas(t, maxArchiveEntries+1)
	if err := rfs.CreateServerFile("./test.zip", content); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeTooManyEntries) {
		t.Fatalf("10001 entradas deben rechazarse en el pre-chequeo, err=%v", err)
	}
	// El pre-chequeo no escribe nada.
	if _, err := rfs.StatServerFile("f00001.txt"); err == nil {
		t.Fatal("el pre-chequeo no debio escribir ninguna entrada")
	}
}

func TestArchiveEntriesTarGzExactlyAtLimitAllowed(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := tarGzConEntradas(t, maxArchiveEntries)
	if err := rfs.CreateServerFile("./test.tar.gz", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.tar.gz"); err != nil {
		t.Fatalf("10000 entradas tar.gz deben pasar el pre-chequeo: %v", err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar.gz"); err != nil {
		t.Fatalf("10000 entradas tar.gz deben extraer: %v", err)
	}
	if _, err := rfs.StatServerFile("f10000.txt"); err != nil {
		t.Fatalf("falta la ultima entrada tar.gz en el limite: %v", err)
	}
}

func TestArchiveEntriesTarGzOverLimitRejected(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := tarGzConEntradas(t, maxArchiveEntries+1)
	if err := rfs.CreateServerFile("./test.tar.gz", content); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.tar.gz")
	if !IsErrorCode(err, ErrCodeTooManyEntries) {
		t.Fatalf("10001 entradas tar.gz deben rechazarse, err=%v", err)
	}
}

func TestArchiveEntriesCountDirsAndIgnored(t *testing.T) {
	// Directorios: 9999 archivos + 2 directorios = 10001 entradas.
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := zipConEntradas(t, maxArchiveEntries-1, "d1", "d2")
	if err := rfs.CreateServerFile("./test.zip", content); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeTooManyEntries) {
		t.Fatalf("directorios deben contar para el limite, err=%v", err)
	}

	// Ignoradas: un archivo en denylist como entrada 10001 tambien cuenta,
	// tanto en el pre-chequeo como en la defensa durante la extraccion.
	fs2, rfs2 := newFsConDenylist(t, []string{"ignorada.txt"})
	defer fs2.TruncateRootDirectory()

	buf := new(bytes.Buffer)
	zw := zip.NewWriter(buf)
	for i := 1; i <= maxArchiveEntries; i++ {
		w, err := zw.Create(fmt.Sprintf("f%05d.txt", i))
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte("x")); err != nil {
			t.Fatal(err)
		}
	}
	w, err := zw.Create("ignorada.txt")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := w.Write([]byte("x")); err != nil {
		t.Fatal(err)
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs2.CreateServerFile("./test.zip", buf.Bytes()); err != nil {
		t.Fatal(err)
	}
	if err := fs2.SpaceAvailableForDecompression(context.Background(), "/", "test.zip"); !IsErrorCode(err, ErrCodeTooManyEntries) {
		t.Fatalf("la entrada ignorada debe contar en el pre-chequeo, err=%v", err)
	}
	if err := fs2.DecompressFile(context.Background(), "/", "test.zip"); !IsErrorCode(err, ErrCodeTooManyEntries) {
		t.Fatalf("la entrada ignorada debe contar en la defensa de extraccion, err=%v", err)
	}
}

func TestArchiveEntriesDefenseDuringExtraction(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := zipConEntradas(t, maxArchiveEntries+1)
	if err := rfs.CreateServerFile("./test.zip", content); err != nil {
		t.Fatal(err)
	}

	// Sin pasar por el pre-chequeo: el contador del handler debe frenar
	// antes de escribir la entrada 10001.
	err := fs.DecompressFile(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeTooManyEntries) {
		t.Fatalf("la defensa en extraccion debe rechazar la 10001, err=%v", err)
	}
	if _, err := rfs.StatServerFile("f10001.txt"); err == nil {
		t.Fatal("la entrada sobre el limite no debio escribirse")
	}
}

// --- Limite total de bytes extraidos (E3.4) ---

func zipConTamanos(t *testing.T, sizes ...int) []byte {
	t.Helper()

	buf := new(bytes.Buffer)
	zw := zip.NewWriter(buf)
	for i, size := range sizes {
		w, err := zw.Create(fmt.Sprintf("f%05d.txt", i+1))
		if err != nil {
			t.Fatalf("crear entrada zip %d: %v", i, err)
		}
		if _, err := w.Write(bytes.Repeat([]byte("x"), size)); err != nil {
			t.Fatalf("escribir entrada zip %d: %v", i, err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatalf("cerrar zip: %v", err)
	}
	return buf.Bytes()
}

func tarGzConTamanos(t *testing.T, sizes ...int) []byte {
	t.Helper()

	buf := new(bytes.Buffer)
	gw := gzip.NewWriter(buf)
	tw := tar.NewWriter(gw)
	for i, size := range sizes {
		hdr := &tar.Header{Name: fmt.Sprintf("f%05d.txt", i+1), Mode: 0o644, Size: int64(size)}
		if err := tw.WriteHeader(hdr); err != nil {
			t.Fatalf("crear entrada tar %d: %v", i, err)
		}
		if _, err := tw.Write(bytes.Repeat([]byte("x"), size)); err != nil {
			t.Fatalf("escribir entrada tar %d: %v", i, err)
		}
	}
	if err := tw.Close(); err != nil {
		t.Fatalf("cerrar tar: %v", err)
	}
	if err := gw.Close(); err != nil {
		t.Fatalf("cerrar gzip: %v", err)
	}
	return buf.Bytes()
}

func conMaxExtractedBytes(t *testing.T, v int64) func() {
	t.Helper()

	old := maxExtractedBytes
	maxExtractedBytes = v
	return func() { maxExtractedBytes = old }
}

func TestArchiveBytesZipExactlyAtLimitAllowed(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 600, 400)); err != nil {
		t.Fatal(err)
	}
	if err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("suma == limite debe pasar el pre-chequeo: %v", err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("suma == limite debe extraer: %v", err)
	}
	st, err := rfs.StatServerFile("f00002.txt")
	if err != nil {
		t.Fatalf("falta f00002.txt: %v", err)
	}
	if st.Size() != 400 {
		t.Fatalf("f00002.txt tiene %d bytes, se esperaban 400", st.Size())
	}
}

func TestArchiveBytesZipOverLimitByOneRejectedPrecheck(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	// NewFs no tiene limite de disco: el tope de bytes debe aplicar igual.
	if fs.MaxDisk() != 0 {
		t.Fatalf("se esperaba MaxDisk ilimitado en el fixture, es %d", fs.MaxDisk())
	}
	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 600, 401)); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeTooLarge) {
		t.Fatalf("suma limite+1 debe rechazarse en el pre-chequeo, err=%v", err)
	}
	if _, err := rfs.StatServerFile("f00001.txt"); err == nil {
		t.Fatal("el pre-chequeo no debio escribir ninguna entrada")
	}
}

func TestArchiveBytesTarGzExactlyAtLimitAllowed(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("./test.tar.gz", tarGzConTamanos(t, 1000)); err != nil {
		t.Fatal(err)
	}
	if err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.tar.gz"); err != nil {
		t.Fatalf("tar.gz en el limite debe pasar el pre-chequeo: %v", err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar.gz"); err != nil {
		t.Fatalf("tar.gz en el limite debe extraer: %v", err)
	}
}

func TestArchiveBytesTarGzOverLimitRejected(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("./test.tar.gz", tarGzConTamanos(t, 1001)); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.tar.gz")
	if !IsErrorCode(err, ErrCodeTooLarge) {
		t.Fatalf("tar.gz sobre el limite debe rechazarse, err=%v", err)
	}
}

func TestArchiveBytesHandlerDefenseRejectsBeforeWritingEntry(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 600, 600)); err != nil {
		t.Fatal(err)
	}

	// Sin pasar por el pre-chequeo: la segunda entrada (600+600 > 1000)
	// debe rechazarse antes de abrir/escribir su destino.
	err := fs.DecompressFile(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeTooLarge) {
		t.Fatalf("la defensa en extraccion debe rechazar la segunda entrada, err=%v", err)
	}
	if _, err := rfs.StatServerFile("f00001.txt"); err != nil {
		t.Fatalf("la primera entrada si debio escribirse: %v", err)
	}
	if _, err := rfs.StatServerFile("f00002.txt"); err == nil {
		t.Fatal("la entrada que excede el limite no debio escribirse")
	}
}

func TestArchiveBytesSingleGzOverLimitByChunks(t *testing.T) {
	defer conMaxExtractedBytes(t, 5000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	buf := new(bytes.Buffer)
	gw := gzip.NewWriter(buf)
	if _, err := gw.Write(bytes.Repeat([]byte("x"), 6000)); err != nil {
		t.Fatal(err)
	}
	if err := gw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs.CreateServerFile("./big.txt.gz", buf.Bytes()); err != nil {
		t.Fatal(err)
	}

	err := fs.DecompressFile(context.Background(), "/", "big.txt.gz")
	if !IsErrorCode(err, ErrCodeTooLarge) {
		t.Fatalf(".gz unico sobre el limite por chunks debe rechazarse, err=%v", err)
	}
	st, err := rfs.StatServerFile("big.txt")
	if err != nil {
		t.Fatalf("el parcial deberia existir: %v", err)
	}
	if st.Size() <= 0 || st.Size() > 5000 {
		t.Fatalf("parcial inesperado: %d bytes (tope 5000)", st.Size())
	}
}

func TestArchiveBytesSingleGzExactlyAtLimitAllowed(t *testing.T) {
	defer conMaxExtractedBytes(t, 5000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	buf := new(bytes.Buffer)
	gw := gzip.NewWriter(buf)
	if _, err := gw.Write(bytes.Repeat([]byte("x"), 5000)); err != nil {
		t.Fatal(err)
	}
	if err := gw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs.CreateServerFile("./big.txt.gz", buf.Bytes()); err != nil {
		t.Fatal(err)
	}

	if err := fs.DecompressFile(context.Background(), "/", "big.txt.gz"); err != nil {
		t.Fatalf(".gz exactamente en el limite debe extraer: %v", err)
	}
	st, err := rfs.StatServerFile("big.txt")
	if err != nil {
		t.Fatal(err)
	}
	if st.Size() != 5000 {
		t.Fatalf("big.txt tiene %d bytes, se esperaban 5000", st.Size())
	}
}

func TestArchiveBytesFiniteQuotaStillDiskSpaceError(t *testing.T) {
	defer conMaxExtractedBytes(t, 10<<30)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()
	fs.SetDiskLimit(500)

	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 600)); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeDiskSpace) {
		t.Fatalf("con cuota finita manda el error de cuota, err=%v", err)
	}
	if IsErrorCode(err, ErrCodeTooLarge) {
		t.Fatal("no debe ser el error de tope cuando manda la cuota")
	}
}

func TestArchiveBytesDirsEmptyAndIgnoredNotCounted(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	// Directorio + archivo vacio + archivo de 1000 bytes: suma = 1000 exacta.
	buf := new(bytes.Buffer)
	zw := zip.NewWriter(buf)
	if _, err := zw.CreateHeader(&zip.FileHeader{Name: "d1/", Method: zip.Store}); err != nil {
		t.Fatal(err)
	}
	w, err := zw.Create("vacio.txt")
	if err != nil {
		t.Fatal(err)
	}
	_ = w
	w, err = zw.Create("f00001.txt")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := w.Write(bytes.Repeat([]byte("x"), 1000)); err != nil {
		t.Fatal(err)
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs.CreateServerFile("./test.zip", buf.Bytes()); err != nil {
		t.Fatal(err)
	}
	if err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("dirs y vacios no suman bytes (debe pasar en el limite exacto): %v", err)
	}

	// Ignorada: 5000 bytes denylisted no cuentan; el resto suma exactamente el tope.
	fs2, rfs2 := newFsConDenylist(t, []string{"ignorada.txt"})
	defer fs2.TruncateRootDirectory()

	buf2 := new(bytes.Buffer)
	zw2 := zip.NewWriter(buf2)
	for _, e := range []struct {
		name string
		size int
	}{{"ignorada.txt", 5000}, {"f00001.txt", 600}, {"f00002.txt", 400}} {
		w, err := zw2.Create(e.name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write(bytes.Repeat([]byte("x"), e.size)); err != nil {
			t.Fatal(err)
		}
	}
	if err := zw2.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs2.CreateServerFile("./test.zip", buf2.Bytes()); err != nil {
		t.Fatal(err)
	}
	if err := fs2.SpaceAvailableForDecompression(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("la ignorada no debe contar bytes (debe pasar): %v", err)
	}
	if err := fs2.DecompressFile(context.Background(), "/", "test.zip"); err != nil {
		t.Fatalf("extraccion con ignorada debe completar: %v", err)
	}
	if _, err := rfs2.StatServerFile("ignorada.txt"); err == nil {
		t.Fatal("la entrada ignorada no debio extraerse")
	}
	if _, err := rfs2.StatServerFile("f00002.txt"); err != nil {
		t.Fatalf("falta f00002.txt: %v", err)
	}
}

func TestArchiveBytesDuplicatesCountedGross(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	buf := new(bytes.Buffer)
	zw := zip.NewWriter(buf)
	for _, ch := range []byte{'a', 'b'} {
		w, err := zw.Create("dup.txt")
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write(bytes.Repeat([]byte{ch}, 600)); err != nil {
			t.Fatal(err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs.CreateServerFile("./test.zip", buf.Bytes()); err != nil {
		t.Fatal(err)
	}

	// El ArchiveFS rechaza duplicados al caminarlos, asi que el
	// pre-chequeo ya rechaza sin escribir nada.
	if err := fs.SpaceAvailableForDecompression(context.Background(), "/", "test.zip"); err == nil {
		t.Fatal("un zip con duplicadas debe rechazarse en el pre-chequeo")
	}
	if _, err := rfs.StatServerFile("dup.txt"); err == nil {
		t.Fatal("el pre-chequeo no debio escribir dup.txt")
	}

	// Defensa en extraccion (sin pre-chequeo): la segunda copia cuenta
	// como escritura independiente (600+600 > 1000) y se rechaza antes
	// de abrir el destino; la primera queda escrita intacta.
	err := fs.DecompressFile(context.Background(), "/", "test.zip")
	if !IsErrorCode(err, ErrCodeTooLarge) {
		t.Fatalf("las duplicadas deben contar como escrituras independientes, err=%v", err)
	}
	file, _, err := fs.File("dup.txt")
	if err != nil {
		t.Fatalf("debio quedar la primera copia: %v", err)
	}
	content := make([]byte, 600)
	if _, err := io.ReadFull(file, content); err != nil {
		t.Fatal(err)
	}
	_ = file.Close()
	if !bytes.Equal(content, bytes.Repeat([]byte{'a'}, 600)) {
		t.Fatal("la primera copia debio quedar intacta")
	}
}

func TestArchiveBytesDeclaredOverflowRejected(t *testing.T) {
	defer conMaxExtractedBytes(t, 1000)()

	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	// TAR valido de 1 byte, con el campo size del header reescrito a
	// MaxInt64 en codificacion base-256 y checksum recalculado.
	raw := tarUnArchivo(t)
	field := raw[124:136]
	for i := range field {
		field[i] = 0
	}
	field[0] = 0x80
	binary.BigEndian.PutUint64(field[4:12], uint64(math.MaxInt64))
	for i := 148; i < 156; i++ {
		raw[i] = ' '
	}
	sum := 0
	for _, b := range raw[:512] {
		sum += int(b)
	}
	copy(raw[148:156], []byte(fmt.Sprintf("%06o\x00 ", sum)))

	if err := rfs.CreateServerFile("./big.tar", raw); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(context.Background(), "/", "big.tar")
	if err == nil {
		t.Fatal("tamano declarado desbordado debe rechazarse en el pre-chequeo")
	}
	// El ArchiveFS ni siquiera puede avanzar sobre una entrada de
	// MaxInt64 (seek invalido): el rechazo llega antes de cualquier
	// suma, y la guarda de overflow del pre-chequeo queda como segunda capa.
	if _, serr := rfs.StatServerFile("big.bin"); serr == nil {
		t.Fatal("nada debio escribirse")
	}
}

func tarUnArchivo(t *testing.T) []byte {
	t.Helper()

	buf := new(bytes.Buffer)
	tw := tar.NewWriter(buf)
	hdr := &tar.Header{Name: "big.bin", Mode: 0o644, Size: 1}
	if err := tw.WriteHeader(hdr); err != nil {
		t.Fatal(err)
	}
	if _, err := tw.Write([]byte("x")); err != nil {
		t.Fatal(err)
	}
	if err := tw.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

// --- Bits especiales de modo en la extraccion (E3.5.1) ---

type entradaConModo struct {
	nombre    string
	mode      int64
	esDir     bool
	contenido string
}

func tarConModos(t *testing.T, entradas []entradaConModo) []byte {
	t.Helper()

	buf := new(bytes.Buffer)
	tw := tar.NewWriter(buf)
	for _, e := range entradas {
		if e.esDir {
			hdr := &tar.Header{Name: e.nombre + "/", Typeflag: tar.TypeDir, Mode: e.mode}
			if err := tw.WriteHeader(hdr); err != nil {
				t.Fatalf("crear directorio tar %s: %v", e.nombre, err)
			}
			continue
		}
		hdr := &tar.Header{Name: e.nombre, Typeflag: tar.TypeReg, Mode: e.mode, Size: int64(len(e.contenido))}
		if err := tw.WriteHeader(hdr); err != nil {
			t.Fatalf("crear entrada tar %s: %v", e.nombre, err)
		}
		if _, err := tw.Write([]byte(e.contenido)); err != nil {
			t.Fatalf("escribir entrada tar %s: %v", e.nombre, err)
		}
	}
	if err := tw.Close(); err != nil {
		t.Fatalf("cerrar tar: %v", err)
	}
	return buf.Bytes()
}

func modoDe(t *testing.T, rfs *rootFs, nombre string) os.FileMode {
	t.Helper()

	st, err := rfs.StatServerFile(nombre)
	if err != nil {
		t.Fatalf("falta %s: %v", nombre, err)
	}
	return st.Mode()
}

func TestArchiveModeSetuidStripped(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := tarConModos(t, []entradaConModo{{nombre: "suid.bin", mode: 0o4755, contenido: "x"}})
	if err := rfs.CreateServerFile("./test.tar", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar"); err != nil {
		t.Fatal(err)
	}
	mode := modoDe(t, rfs, "suid.bin")
	if mode&os.ModeSetuid != 0 {
		t.Fatalf("el bit setuid no debio propagarse, mode=%v", mode)
	}
	if mode.Perm() != 0o755 {
		t.Fatalf("los permisos normales 0755 deben conservarse, mode=%v", mode)
	}
}

func TestArchiveModeSetgidStripped(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := tarConModos(t, []entradaConModo{{nombre: "sgid.bin", mode: 0o2755, contenido: "x"}})
	if err := rfs.CreateServerFile("./test.tar", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar"); err != nil {
		t.Fatal(err)
	}
	mode := modoDe(t, rfs, "sgid.bin")
	if mode&os.ModeSetgid != 0 {
		t.Fatalf("el bit setgid no debio propagarse, mode=%v", mode)
	}
	if mode.Perm() != 0o755 {
		t.Fatalf("los permisos normales 0755 deben conservarse, mode=%v", mode)
	}
}

func TestArchiveModeStickyBitDirNotPropagated(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := tarConModos(t, []entradaConModo{
		{nombre: "stickydir", mode: 0o1755, esDir: true},
		{nombre: "stickydir/f.txt", mode: 0o644, contenido: "x"},
	})
	if err := rfs.CreateServerFile("./test.tar", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar"); err != nil {
		t.Fatal(err)
	}
	mode := modoDe(t, rfs, "stickydir")
	if mode&os.ModeSticky != 0 {
		t.Fatalf("el bit sticky no debio propagarse al directorio, mode=%v", mode)
	}
	if !mode.IsDir() || mode.Perm() != 0o755 {
		t.Fatalf("el directorio debe quedar 0755, mode=%v", mode)
	}
	_ = modoDe(t, rfs, "stickydir/f.txt")
}

func TestArchiveModeNormalPermsPreserved(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	content := tarConModos(t, []entradaConModo{
		{nombre: "privado.txt", mode: 0o640, contenido: "x"},
		{nombre: "ejecutable.sh", mode: 0o755, contenido: "#!/bin/sh\n"},
	})
	if err := rfs.CreateServerFile("./test.tar", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar"); err != nil {
		t.Fatal(err)
	}
	if mode := modoDe(t, rfs, "privado.txt"); mode.Perm() != 0o640 {
		t.Fatalf("privado.txt debe conservar 0640, mode=%v", mode)
	}
	if mode := modoDe(t, rfs, "ejecutable.sh"); mode.Perm() != 0o755 {
		t.Fatalf("ejecutable.sh debe conservar 0755, mode=%v", mode)
	}
}

func TestArchiveModePreexistingFileKeepsPerms(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("keep.bin", []byte("viejo")); err != nil {
		t.Fatal(err)
	}
	ruta := filepath.Join(rfs.root, "server", "keep.bin")
	if err := os.Chmod(ruta, 0o600); err != nil {
		t.Fatal(err)
	}

	content := tarConModos(t, []entradaConModo{{nombre: "keep.bin", mode: 0o777, contenido: "nuevo-contenido"}})
	if err := rfs.CreateServerFile("./test.tar", content); err != nil {
		t.Fatal(err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.tar"); err != nil {
		t.Fatal(err)
	}

	if mode := modoDe(t, rfs, "keep.bin"); mode.Perm() != 0o600 {
		t.Fatalf("el archivo preexistente debe conservar 0600, mode=%v", mode)
	}
	data, err := os.ReadFile(ruta)
	if err != nil {
		t.Fatal(err)
	}
	if string(data) != "nuevo-contenido" {
		t.Fatalf("el contenido si debe sobrescribirse, es %q", data)
	}
}

func TestArchiveModeZipSetuidStripped(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	buf := new(bytes.Buffer)
	zw := zip.NewWriter(buf)
	hdr := &zip.FileHeader{Name: "zsuid.bin", Method: zip.Store}
	hdr.SetMode(os.ModeSetuid | 0o755)
	w, err := zw.CreateHeader(hdr)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := w.Write([]byte("x")); err != nil {
		t.Fatal(err)
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs.CreateServerFile("./test.zip", buf.Bytes()); err != nil {
		t.Fatal(err)
	}
	if err := fs.DecompressFile(context.Background(), "/", "test.zip"); err != nil {
		t.Fatal(err)
	}
	mode := modoDe(t, rfs, "zsuid.bin")
	if mode&os.ModeSetuid != 0 {
		t.Fatalf("el bit setuid del ZIP no debio propagarse, mode=%v", mode)
	}
	if mode.Perm() != 0o755 {
		t.Fatalf("los permisos normales 0755 deben conservarse, mode=%v", mode)
	}
}

// --- Cancelacion por contexto en la extraccion (E3.5.2) ---

func contextoCancelado(t *testing.T) context.Context {
	t.Helper()

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	return ctx
}

func assertErrorContexto(t *testing.T, err error) {
	t.Helper()

	if err == nil {
		t.Fatal("se esperaba el error de contexto cancelado y no hubo error")
	}
	if errors.Is(err, context.Canceled) || strings.Contains(err.Error(), "context canceled") {
		return
	}
	t.Fatalf("se esperaba un error de cancelacion, err=%v", err)
}

func TestContextPrecheckCancelledFiniteQuota(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()
	fs.SetDiskLimit(1 << 30)

	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 10)); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(contextoCancelado(t), "/", "test.zip")
	assertErrorContexto(t, err)
}

func TestContextPrecheckCancelledUnlimited(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if fs.MaxDisk() != 0 {
		t.Fatalf("se esperaba MaxDisk ilimitado en el fixture, es %d", fs.MaxDisk())
	}
	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 10)); err != nil {
		t.Fatal(err)
	}
	err := fs.SpaceAvailableForDecompression(contextoCancelado(t), "/", "test.zip")
	assertErrorContexto(t, err)
}

func TestContextDecompressZipCancelledWritesNothing(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("./test.zip", zipConTamanos(t, 10, 10)); err != nil {
		t.Fatal(err)
	}
	err := fs.DecompressFile(contextoCancelado(t), "/", "test.zip")
	assertErrorContexto(t, err)
	if _, err := rfs.StatServerFile("f00001.txt"); err == nil {
		t.Fatal("con el contexto cancelado no debio escribirse ninguna entrada")
	}
}

func TestContextDecompressTarGzCancelledWritesNothing(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	if err := rfs.CreateServerFile("./test.tar.gz", tarGzConTamanos(t, 10, 10)); err != nil {
		t.Fatal(err)
	}
	err := fs.DecompressFile(contextoCancelado(t), "/", "test.tar.gz")
	assertErrorContexto(t, err)
	if _, err := rfs.StatServerFile("f00001.txt"); err == nil {
		t.Fatal("con el contexto cancelado no debio escribirse ninguna entrada")
	}
}

func TestContextSingleGzCancelledBeforeBlocks(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	buf := new(bytes.Buffer)
	gw := gzip.NewWriter(buf)
	if _, err := gw.Write(bytes.Repeat([]byte("x"), 6000)); err != nil {
		t.Fatal(err)
	}
	if err := gw.Close(); err != nil {
		t.Fatal(err)
	}
	if err := rfs.CreateServerFile("./big.txt.gz", buf.Bytes()); err != nil {
		t.Fatal(err)
	}

	err := fs.DecompressFile(contextoCancelado(t), "/", "big.txt.gz")
	assertErrorContexto(t, err)
	// El destino se crea antes del bucle de bloques (comportamiento previo);
	// lo que se fija aqui es que ningun bloque llego a escribirse.
	st, err := rfs.StatServerFile("big.txt")
	if err != nil {
		t.Fatalf("se esperaba el destino creado y vacio: %v", err)
	}
	if st.Size() != 0 {
		t.Fatalf("con el contexto cancelado no debio escribirse ningun bloque, size=%d", st.Size())
	}
}

// lectorQueCancela cancela el contexto tras leer al menos limite bytes del
// stream comprimido, de forma determinista respecto a los datos leidos
// (sin temporizadores ni goroutines).
type lectorQueCancela struct {
	r      io.Reader
	limite int
	leidos int
	cancel context.CancelFunc
	hecho  bool
}

func (l *lectorQueCancela) Read(p []byte) (int, error) {
	n, err := l.r.Read(p)
	if n > 0 {
		l.leidos += n
		if !l.hecho && l.leidos >= l.limite {
			l.cancel()
			l.hecho = true
		}
	}
	return n, err
}

func extraerConLectorQueCancela(t *testing.T, fs *Filesystem, contenido []byte, nombre string, limite int) (context.Context, error) {
	t.Helper()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	lector := &lectorQueCancela{r: bytes.NewReader(contenido), limite: limite, cancel: cancel}
	format, input, err := archives.Identify(ctx, nombre, lector)
	if err != nil {
		t.Fatalf("identify: %v", err)
	}
	err = fs.extractStream(ctx, extractStreamOptions{
		FileName:  nombre,
		Directory: "/",
		Format:    format,
		Reader:    input,
	})
	return ctx, err
}

func TestContextCancelDuringLargeEntry(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	// TAR sin comprimir: el stream es la entrada misma, asi que el lector
	// que cancela (umbral 66000) dispara en plena copia de la entrada, ya
	// pasada la deteccion de formato (Identify solo lee 1024 bytes).
	const tamano = 1 << 20
	content := tarConModos(t, []entradaConModo{
		{nombre: "f00001.txt", mode: 0o644, contenido: strings.Repeat("x", tamano)},
	})
	_, err := extraerConLectorQueCancela(t, fs, content, "test.tar", 66000)
	assertErrorContexto(t, err)

	// Sin rollback (E3.5.2 no implementa limpieza): debe quedar un parcial
	// de la copia interrumpida, ni vacio (eso seria cancelar antes de
	// copiar) ni completo (eso seria no haber cancelado).
	st, serr := rfs.StatServerFile("f00001.txt")
	if serr != nil {
		t.Fatalf("la copia interrumpida debio dejar un parcial: %v", serr)
	}
	if st.Size() <= 0 || st.Size() >= tamano {
		t.Fatalf("parcial inesperado tras cancelar a mitad de copia: size=%d (total=%d)", st.Size(), tamano)
	}
}

func TestContextCancelBetweenEntries(t *testing.T) {
	fs, rfs := NewFs()
	defer fs.TruncateRootDirectory()

	// TAR sin comprimir con umbral 2600: Identify lee 1024 bytes (sin
	// cancelar), la entrada 1 ocupa hasta el byte 2560 (cabecera 512 +
	// contenido 2048 paginado) y la lectura de la cabecera de la entrada 2
	// cruza el umbral. La cancelacion llega despues del callback de la
	// primera entrada y antes de escribir la segunda.
	x2000 := strings.Repeat("x", 2000)
	content := tarConModos(t, []entradaConModo{
		{nombre: "f00001.txt", mode: 0o644, contenido: x2000},
		{nombre: "f00002.txt", mode: 0o644, contenido: x2000},
		{nombre: "f00003.txt", mode: 0o644, contenido: x2000},
	})
	_, err := extraerConLectorQueCancela(t, fs, content, "test.tar", 2600)
	assertErrorContexto(t, err)

	// La primera entrada se completo antes de la cancelacion y permanece.
	st, serr := rfs.StatServerFile("f00001.txt")
	if serr != nil {
		t.Fatalf("la primera entrada debio quedar completa: %v", serr)
	}
	if st.Size() != 2000 {
		t.Fatalf("la primera entrada quedo incompleta: size=%d", st.Size())
	}
	if _, serr := rfs.StatServerFile("f00002.txt"); serr == nil {
		t.Fatal("la segunda entrada no debio escribirse tras la cancelacion")
	}
	if _, serr := rfs.StatServerFile("f00003.txt"); serr == nil {
		t.Fatal("la tercera entrada no debio escribirse tras la cancelacion")
	}
}
