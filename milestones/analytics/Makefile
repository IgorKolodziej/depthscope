PDFLATEX ?= pdflatex
DOCUMENTS := DepthScope_Report DepthScope_Tests DepthScope_Presentation
PDFS := $(addsuffix .pdf,$(DOCUMENTS))

.PHONY: pdf clean
pdf: $(PDFS)

DepthScope_Report.pdf: source/system-architecture.pdf source/eda_depth_timeseries.pdf source/eda_distributions.pdf source/model_ablation_and_forecasts.pdf source/execution_policy_comparison.pdf
DepthScope_Presentation.pdf: source/system-architecture.pdf source/eda_depth_timeseries.pdf source/eda_distributions.pdf source/model_ablation_and_forecasts.pdf source/execution_policy_comparison.pdf

source/system-architecture.pdf: source/system-architecture.tex
	$(PDFLATEX) -interaction=nonstopmode -halt-on-error -output-directory=source $<
	rm -f source/system-architecture.aux source/system-architecture.log

%.pdf: source/%.tex source/article-style.tex
	mkdir -p build
	$(PDFLATEX) -interaction=nonstopmode -halt-on-error -output-directory=build $<
	$(PDFLATEX) -interaction=nonstopmode -halt-on-error -output-directory=build $<
	cp build/$@ $@

clean:
	rm -rf build
