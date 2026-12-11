// SPDX-License-Identifier: MIT
// SPDX-FileCopyrightText: Copyright (c) 2024 Matthew Penner

//go:build unix

package ufs_test

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/pterodactyl/wings/internal/ufs"
)

// contarFDs devuelve el numero de descriptores abiertos por el proceso.
// La propia lectura abre un fd transitorio, pero se usa el mismo metodo
// en ambas mediciones, asi que la comparacion es consistente.
func contarFDs(t *testing.T) int {
	t.Helper()

	entries, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Fatalf("leer /proc/self/fd: %v", err)
	}
	return len(entries)
}

// prepararRaizConEscape crea una raiz de servidor falsa con dos symlinks
// que escapan: uno de directorio ("link" -> fuera/sub) y uno de archivo
// ("linkfile" -> fuera/target.txt).
func prepararRaizConEscape(t *testing.T) (root string, fuera string) {
	t.Helper()

	tmp := t.TempDir()
	root = filepath.Join(tmp, "root")
	fuera = filepath.Join(tmp, "fuera")
	if err := os.Mkdir(root, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(fuera, "sub"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(fuera, "target.txt"), []byte("fuera"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(fuera, filepath.Join(root, "link")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(fuera, "target.txt"), filepath.Join(root, "linkfile")); err != nil {
		t.Fatal(err)
	}
	return root, fuera
}

// operacionesQueEscapan ejercita rutas cuyo directorio padre atraviesa el
// symlink "link" con un componente adicional ("link/sub/..."), de modo que
// la apertura tiene exito siguiendo el enlace y es la validacion posterior
// de openat (solo en el fallback) la que debe rechazarlas.
func operacionesQueEscapan(t *testing.T, fs *ufs.UnixFS) {
	t.Helper()

	if f, err := fs.Create("link/sub/evil.txt"); err == nil {
		_ = f.Close()
		t.Error("Create bajo symlink escapado debe fallar")
	}
	if f, err := fs.Touch("link/sub/evil.txt", ufs.O_RDWR|ufs.O_CREATE, 0o644); err == nil {
		_ = f.Close()
		t.Error("Touch bajo symlink escapado debe fallar")
	}
	if f, err := fs.OpenFile("link/sub/evil.txt", ufs.O_RDONLY, 0); err == nil {
		_ = f.Close()
		t.Error("OpenFile bajo symlink escapado debe fallar")
	}
	if err := fs.Mkdir("link/sub/nuevo", 0o755); err == nil {
		t.Error("Mkdir bajo symlink escapado debe fallar")
	}
	if _, err := fs.ReadDir("link/sub"); err == nil {
		t.Error("ReadDir bajo symlink escapado debe fallar")
	}
}

func TestOpenatFallbackNoFiltraFDs(t *testing.T) {
	root, fuera := prepararRaizConEscape(t)

	fs, err := ufs.NewUnixFS(root, false)
	if err != nil {
		t.Fatal(err)
	}

	// Calentamiento: absorbe cualquier fd perezoso de la primera pasada.
	operacionesQueEscapan(t, fs)
	antes := contarFDs(t)

	for i := 0; i < 50; i++ {
		operacionesQueEscapan(t, fs)
	}

	if despues := contarFDs(t); despues != antes {
		t.Fatalf("el fallback openat filtro descriptores: antes=%d despues=%d", antes, despues)
	}
	if _, err := os.Stat(filepath.Join(fuera, "sub", "evil.txt")); err == nil {
		t.Fatal("no debio crearse nada fuera de la raiz")
	}
}

func TestOpenat2ControlNoFiltraFDs(t *testing.T) {
	root, _ := prepararRaizConEscape(t)

	fs, err := ufs.NewUnixFS(root, true)
	if err != nil {
		t.Fatal(err)
	}

	operacionesQueEscapan(t, fs)
	antes := contarFDs(t)

	for i := 0; i < 50; i++ {
		operacionesQueEscapan(t, fs)
	}

	if despues := contarFDs(t); despues != antes {
		t.Fatalf("openat2 filtro descriptores: antes=%d despues=%d", antes, despues)
	}

	// Control positivo: una apertura legitima sigue funcionando y su fd
	// se cierra al cerrar el File.
	f, err := fs.Create("ok.txt")
	if err != nil {
		t.Fatalf("Create legitimo debe funcionar: %v", err)
	}
	if err := f.Close(); err != nil {
		t.Fatal(err)
	}
	if despues := contarFDs(t); despues != antes {
		t.Fatalf("fd no devuelto tras cerrar el archivo legitimo: antes=%d despues=%d", antes, despues)
	}
}

func TestOpenatFallbackSymlinkFinalNoFiltraFDs(t *testing.T) {
	root, _ := prepararRaizConEscape(t)

	fs, err := ufs.NewUnixFS(root, false)
	if err != nil {
		t.Fatal(err)
	}

	operar := func() {
		// El symlink es el componente final: O_NOFOLLOW debe hacer fallar
		// el propio syscall, sin llegar a la validacion posterior.
		if f, err := fs.Touch("linkfile", ufs.O_RDWR|ufs.O_CREATE, 0o644); err == nil {
			_ = f.Close()
			t.Error("Touch sobre symlink final escapado debe fallar")
		}
	}

	operar()
	antes := contarFDs(t)
	for i := 0; i < 50; i++ {
		operar()
	}
	if despues := contarFDs(t); despues != antes {
		t.Fatalf("descriptores filtrados con symlink final: antes=%d despues=%d", antes, despues)
	}
}
