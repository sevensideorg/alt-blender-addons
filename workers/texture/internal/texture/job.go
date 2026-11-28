// SPDX-License-Identifier: MIT
package texture

import (
	"errors"
	"fmt"
	"image"
	"image/jpeg"
	"image/png"
	"io"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"sync"

	"image/draw"
)

type Job struct {
	Version      int    `json:"version"`
	Source       string `json:"source"`
	Destination  string `json:"destination"`
	MaxDimension int    `json:"max_dimension"`
	Format       string `json:"format"`
	Quality      int    `json:"quality"`
	ColorSpace   string `json:"color_space"`
	SourceSize   int64  `json:"source_size"`
	SourceMTime  int64  `json:"source_mtime_ns"`
}

type Result struct {
	Version int    `json:"version"`
	Width   int    `json:"width"`
	Height  int    `json:"height"`
	Format  string `json:"format"`
}

func checkSource(job Job) error {
	info, err := os.Stat(job.Source)
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Size() != job.SourceSize || info.ModTime().UnixNano() != job.SourceMTime {
		return errors.New("source changed or is not a regular file")
	}
	return nil
}

// Run handles one bounded job. The caller owns the final publication transaction.
func Run(job Job) (Result, error) {
	result := Result{Version: 1, Format: job.Format}
	if job.Version != 1 || job.MaxDimension < 1 || job.MaxDimension > 65536 {
		return result, errors.New("unsupported protocol or dimensions")
	}
	if job.Format != "PNG" && job.Format != "JPEG" {
		return result, errors.New("unsupported output format")
	}
	if job.ColorSpace != "sRGB" && job.ColorSpace != "Non-Color" {
		return result, errors.New("unsupported color space")
	}
	if job.ColorSpace == "Non-Color" && job.Format != "PNG" {
		return result, errors.New("data images require PNG")
	}
	if job.Quality < 1 || job.Quality > 100 {
		return result, errors.New("quality must be between 1 and 100")
	}
	if !filepath.IsAbs(job.Source) || !filepath.IsAbs(job.Destination) {
		return result, errors.New("paths must be absolute")
	}
	if err := checkSource(job); err != nil {
		return result, err
	}
	input, err := os.Open(job.Source)
	if err != nil {
		return result, err
	}
	defer input.Close()
	config, format, err := image.DecodeConfig(input)
	if err != nil {
		return result, err
	}
	// Limit each worker to one decoded 8K image (100 million pixels maximum).
	if config.Width < 1 || config.Height < 1 || int64(config.Width)*int64(config.Height) > 100_000_000 {
		return result, errors.New("image exceeds worker pixel budget")
	}
	if format != "png" && format != "jpeg" {
		return result, errors.New("unsupported input format")
	}
	if _, err = input.Seek(0, io.SeekStart); err != nil {
		return result, err
	}
	if format == "png" {
		header := make([]byte, 26)
		if _, err = io.ReadFull(input, header); err != nil {
			return result, err
		}
		if header[24] != 8 || (header[25] != 2 && header[25] != 6) {
			return result, errors.New("worker accepts 8-bit RGB/RGBA PNG only")
		}
		if _, err = input.Seek(0, io.SeekStart); err != nil {
			return result, err
		}
	}
	source, _, err := image.Decode(input)
	if err != nil {
		return result, err
	}
	if job.Format == "JPEG" {
		if opaque, ok := source.(interface{ Opaque() bool }); !ok || !opaque.Opaque() {
			return result, errors.New("JPEG would discard alpha")
		}
	}
	width, height := config.Width, config.Height
	if longest := max(width, height); longest > job.MaxDimension {
		scale := float64(job.MaxDimension) / float64(longest)
		width = max(1, int(math.RoundToEven(float64(width)*scale)))
		height = max(1, int(math.RoundToEven(float64(height)*scale)))
		if opaque, ok := source.(interface{ Opaque() bool }); !ok || !opaque.Opaque() {
			return result, errors.New("alpha resizing uses the Blender fallback")
		}
		if config.Width%width != 0 || config.Height%height != 0 {
			return result, errors.New("fractional resizing uses the Blender fallback")
		}
		resized := image.NewNRGBA(image.Rect(0, 0, width, height))
		boxScale(resized, source)
		source = resized
	}
	if err := checkSource(job); err != nil {
		return result, err
	}
	// O_EXCL protects both the source and existing files, including symlinks.
	output, err := os.OpenFile(job.Destination, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	complete := false
	defer func() {
		output.Close()
		if !complete {
			os.Remove(job.Destination)
		}
	}()
	if job.Format == "PNG" {
		encoder := png.Encoder{CompressionLevel: png.BestSpeed}
		err = encoder.Encode(output, source)
	} else {
		err = jpeg.Encode(output, source, &jpeg.Options{Quality: job.Quality})
	}
	if err != nil {
		return result, err
	}
	if err = output.Close(); err != nil {
		return result, err
	}
	if err = checkSource(job); err != nil {
		return result, fmt.Errorf("after encoding: %w", err)
	}
	result.Width, result.Height = width, height
	complete = true
	return result, nil
}

// Integer area reduction avoids full-image float buffers for opaque images.
// Rows are independent; cap parallelism to four without multiplying image buffers.
func boxScale(destination *image.NRGBA, source image.Image) {
	bounds := source.Bounds()
	input, ok := source.(*image.NRGBA)
	if !ok {
		input = image.NewNRGBA(image.Rect(0, 0, bounds.Dx(), bounds.Dy()))
		draw.Draw(input, input.Bounds(), source, bounds.Min, draw.Src)
	}
	width, height := destination.Bounds().Dx(), destination.Bounds().Dy()
	dx, dy := bounds.Dx()/width, bounds.Dy()/height
	divisor := uint64(dx * dy)
	workers := min(4, runtime.GOMAXPROCS(0), height)
	var group sync.WaitGroup
	for worker := 0; worker < workers; worker++ {
		group.Add(1)
		go func(first int) {
			defer group.Done()
			for y := first; y < height; y += workers {
				for x := 0; x < width; x++ {
					var red, green, blue uint64
					for sy := y * dy; sy < (y+1)*dy; sy++ {
						offset := sy*input.Stride + x*dx*4
						for sx := 0; sx < dx; sx++ {
							red += uint64(input.Pix[offset])
							green += uint64(input.Pix[offset+1])
							blue += uint64(input.Pix[offset+2])
							offset += 4
						}
					}
					output := y*destination.Stride + x*4
					destination.Pix[output] = uint8((red + divisor/2) / divisor)
					destination.Pix[output+1] = uint8((green + divisor/2) / divisor)
					destination.Pix[output+2] = uint8((blue + divisor/2) / divisor)
					destination.Pix[output+3] = 255
				}
			}
		}(worker)
	}
	group.Wait()
}
