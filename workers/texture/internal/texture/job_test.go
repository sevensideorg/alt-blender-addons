package texture

import (
	"image"
	"image/color"
	"image/jpeg"
	"image/png"
	"os"
	"path/filepath"
	"testing"
)

func fixture(t *testing.T, alpha byte) Job {
	t.Helper()
	directory := t.TempDir()
	source := filepath.Join(directory, "source.png")
	file, err := os.Create(source)
	if err != nil {
		t.Fatal(err)
	}
	pixels := image.NewNRGBA(image.Rect(0, 0, 8, 4))
	for y := 0; y < 4; y++ {
		for x := 0; x < 8; x++ {
			pixels.SetNRGBA(x, y, color.NRGBA{R: 200, G: 80, B: 40, A: alpha})
		}
	}
	if err := png.Encode(file, pixels); err != nil {
		t.Fatal(err)
	}
	file.Close()
	stat, err := os.Stat(source)
	if err != nil {
		t.Fatal(err)
	}
	return Job{Version: 1, Source: source, Destination: filepath.Join(directory, "output.png"),
		MaxDimension: 4, Format: "PNG", Quality: 90, ColorSpace: "sRGB",
		SourceSize: stat.Size(), SourceMTime: stat.ModTime().UnixNano()}
}

func TestUnscaledImagePreservesAlpha(t *testing.T) {
	job := fixture(t, 128)
	job.MaxDimension = 16
	result, err := Run(job)
	if err != nil {
		t.Fatal(err)
	}
	if result.Width != 8 || result.Height != 4 {
		t.Fatal(result)
	}
	file, err := os.Open(job.Destination)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	pixels, err := png.Decode(file)
	if err != nil {
		t.Fatal(err)
	}
	value := color.NRGBAModel.Convert(pixels.At(1, 1)).(color.NRGBA)
	// Premultiplication rounding may change RGB by one code value.
	if value.A != 128 || value.R < 199 || value.R > 201 || value.G < 79 || value.G > 81 {
		t.Fatal(value)
	}
}

func TestRejectsChangedSourceAndExistingDestination(t *testing.T) {
	for _, test := range []string{"source", "mtime", "destination", "format", "version", "alpha", "alpha-resize", "fractional"} {
		t.Run(test, func(t *testing.T) {
			job := fixture(t, 255)
			if test == "alpha" || test == "alpha-resize" {
				job = fixture(t, 128)
			}
			switch test {
			case "source":
				job.SourceSize++
			case "mtime":
				job.SourceMTime++
			case "destination":
				if err := os.WriteFile(job.Destination, []byte("keep"), 0600); err != nil {
					t.Fatal(err)
				}
			case "format":
				job.Format = "EXR"
			case "version":
				job.Version = 2
			case "alpha":
				job.Format = "JPEG"
			case "fractional":
				job = fixture(t, 255)
				job.MaxDimension = 3
			}
			if _, err := Run(job); err == nil {
				t.Fatal("expected rejection")
			}
			if test == "destination" {
				content, _ := os.ReadFile(job.Destination)
				if string(content) != "keep" {
					t.Fatal("existing output changed")
				}
			} else if _, err := os.Stat(job.Destination); !os.IsNotExist(err) {
				t.Fatal("failed job left output")
			}
		})
	}
}

func TestOpaqueReduction(t *testing.T) {
	job := fixture(t, 255)
	result, err := Run(job)
	if err != nil {
		t.Fatal(err)
	}
	if result.Width != 4 || result.Height != 2 {
		t.Fatal(result)
	}
}

// The fixture source is created with os.Create, so it reflects this process's umask.
func TestOutputUsesNormalCreationPermissions(t *testing.T) {
	job := fixture(t, 255)
	if _, err := Run(job); err != nil {
		t.Fatal(err)
	}
	input, err := os.Stat(job.Source)
	if err != nil {
		t.Fatal(err)
	}
	output, err := os.Stat(job.Destination)
	if err != nil {
		t.Fatal(err)
	}
	if output.Mode().Perm() != input.Mode().Perm() {
		t.Fatalf("output mode %o, expected %o", output.Mode().Perm(), input.Mode().Perm())
	}
}

func TestJPEGInputAndOutput(t *testing.T) {
	job := fixture(t, 255)
	job.Format = "JPEG"
	if _, err := Run(job); err != nil {
		t.Fatal(err)
	}
	file, err := os.Open(job.Destination)
	if err != nil {
		t.Fatal(err)
	}
	pixels, err := jpeg.Decode(file)
	file.Close()
	if err != nil || pixels.Bounds().Dx() != 4 {
		t.Fatal(err)
	}
	job.Source = job.Destination
	stat, _ := os.Stat(job.Source)
	job.SourceSize, job.SourceMTime = stat.Size(), stat.ModTime().UnixNano()
	job.Destination = filepath.Join(filepath.Dir(job.Source), "roundtrip.png")
	job.Format = "PNG"
	job.MaxDimension = 2
	if _, err := Run(job); err != nil {
		t.Fatal(err)
	}
}

func TestSixteenBitPNGUsesFallback(t *testing.T) {
	job := fixture(t, 255)
	file, err := os.Create(job.Source)
	if err != nil {
		t.Fatal(err)
	}
	image16 := image.NewNRGBA64(image.Rect(0, 0, 8, 4))
	if err := png.Encode(file, image16); err != nil {
		t.Fatal(err)
	}
	file.Close()
	stat, _ := os.Stat(job.Source)
	job.SourceSize, job.SourceMTime = stat.Size(), stat.ModTime().UnixNano()
	if _, err := Run(job); err == nil {
		t.Fatal("16-bit PNG accepted")
	}
	if _, err := os.Stat(job.Destination); !os.IsNotExist(err) {
		t.Fatal("failed job left output")
	}
}
