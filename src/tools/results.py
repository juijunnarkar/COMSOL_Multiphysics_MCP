"""Results evaluation and export tools for COMSOL MCP Server."""

from typing import Optional, Union, Sequence
from pathlib import Path
from mcp.server.fastmcp import FastMCP

from .physics import _component_with_geometry, _numbered_tag
from .session import session_manager


STAT_OPERATIONS = {"max": "Max", "min": "Min", "average": "Av", "integral": "Int"}
STAT_DIMENSIONS = {3: {"domain": "Volume", "boundary": "Surface"}, 2: {"domain": "Surface", "boundary": "Line"}}


def _space_dimension(model) -> int:
    """Space dimension of the first geometry. A model with no readable geometry counts as 3D."""
    try:
        comp, geom_tag = _component_with_geometry(model.java)
        return int(comp.geom(geom_tag).getSDim())
    except Exception:
        return 3


def evaluate_stat(
    model,
    operation: str,
    expression: str,
    entity_type: str,
    entities: Sequence[int],
    unit: Optional[str] = None,
    dataset: Optional[str] = None,
) -> dict:
    """
    Evaluate a max, min, average, or integral over 2D or 3D domains or boundaries.

    The value comes from a COMSOL numerical node, which the function removes
    after it reads the value. The result reports the entities COMSOL applied.
    """
    if operation not in STAT_OPERATIONS:
        return {"success": False, "error": f"Unknown operation: {operation}. Use one of {sorted(STAT_OPERATIONS)}."}
    if entity_type not in STAT_DIMENSIONS[3]:
        return {"success": False, "error": f"Unknown entity_type: {entity_type}. Use one of {sorted(STAT_DIMENSIONS[3])}."}
    try:
        requested = [int(e) for e in entities]
    except (TypeError, ValueError):
        return {"success": False, "error": f"Entity numbers must be integers: {entities}"}
    if not requested or any(e < 1 for e in requested):
        return {"success": False, "error": f"Entity numbers must be 1 or greater: {entities}"}

    numerical = model.java.result().numerical()
    existing = {str(t) for t in numerical.tags()}
    i = 1
    while f"stat{i}" in existing:
        i += 1
    tag = f"stat{i}"
    names = STAT_DIMENSIONS.get(_space_dimension(model), STAT_DIMENSIONS[3])
    node_type = STAT_OPERATIONS[operation] + names[entity_type]
    try:
        node = numerical.create(tag, node_type)
        try:
            if dataset:
                node.set("data", dataset)
            node.selection().set(requested)
            applied = [int(e) for e in node.selection().entities()]
            missing = sorted(set(requested) - set(applied))
            if missing:
                return {"success": False, "error": f"COMSOL did not apply {entity_type} entities {missing}."}
            node.set("expr", [expression])
            if unit:
                node.set("unit", [unit])
            value = float(node.getReal()[0][0])
        finally:
            numerical.remove(tag)
    except Exception as e:
        return {"success": False, "error": f"Failed to evaluate {operation} of {expression}: {str(e).strip().splitlines()[0]}"}
    return {
        "success": True,
        "operation": operation,
        "expression": expression,
        "entity_type": entity_type,
        "entities": applied,
        "unit": unit,
        "value": value,
    }


def _set_properties(node, properties: Optional[dict]) -> None:
    for name, value in (properties or {}).items():
        # COMSOL has no single set overload for a Python int, so numbers go as strings.
        if isinstance(value, (list, tuple)):
            value = [[str(v) for v in row] if isinstance(row, (list, tuple)) else str(row) for row in value]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        node.set(name, value)


def _select(node, spec: dict) -> None:
    """Apply a selection from a plot feature spec. geometry and dimension are optional."""
    if spec.get("entities") is None:
        return
    selection = node.selection()
    if spec.get("geometry"):
        selection.geom(spec["geometry"], int(spec["dimension"]))
    selection.set([int(e) for e in spec["entities"]])


def add_dataset(model, dataset_type: str, properties: Optional[dict] = None, label: Optional[str] = None) -> dict:
    """Add a results dataset, such as a CutPlane, CutLine3D, Mirror3D, or Array3D."""
    datasets = model.java.result().dataset()
    tag = _numbered_tag(datasets, "rds")
    try:
        node = datasets.create(tag, dataset_type)
        _set_properties(node, properties)
        if label:
            node.label(label)
    except Exception as e:
        return {"success": False, "error": f"Failed to add dataset {dataset_type}: {str(e).splitlines()[0]}"}
    return {"success": True, "dataset": tag, "type": dataset_type}


def add_plot(
    model,
    group_type: str,
    features: Sequence[dict],
    dataset: Optional[str] = None,
    label: Optional[str] = None,
    properties: Optional[dict] = None,
) -> dict:
    """
    Add a plot group with its plot features, then run it.

    Each feature is a dict with type, and optional properties, entities, geometry, dimension,
    and subfeatures. A subfeature has the same keys, for example a Color Expression on a Streamline.
    """
    if not features:
        return {"success": False, "error": "Give at least one plot feature."}
    result = model.java.result()
    tag = _numbered_tag(result, "pg")
    try:
        group = result.create(tag, group_type)
        if dataset:
            group.set("data", dataset)
        _set_properties(group, properties)
        if label:
            group.label(label)
        made = []
        for spec in features:
            ftag = f"{spec['type'][:4].lower()}{len(made) + 1}"
            node = group.create(ftag, spec["type"])
            _set_properties(node, spec.get("properties"))
            _select(node, spec)
            for j, sub in enumerate(spec.get("subfeatures", ()), start=1):
                child = node.create(f"{sub['type'][:3].lower()}{j}", sub["type"])
                _set_properties(child, sub.get("properties"))
                _select(child, sub)
            made.append(ftag)
        group.run()
    except Exception as e:
        detail = " ".join(str(e).split())[:500]
        return {"success": False, "error": f"Failed to add plot {group_type}: {detail}"}
    return {"success": True, "plot_group": tag, "features": made}


def clear_plots(model) -> dict:
    """Remove all plot groups and the datasets that add_dataset made, so a rerun starts clean."""
    result = model.java.result()
    groups = [str(t) for t in result.tags()]
    for tag in groups:
        result.remove(tag)
    added = [str(t) for t in result.dataset().tags() if str(t).startswith("rds")]
    for tag in added:
        result.dataset().remove(tag)
    return {"success": True, "plot_groups": groups, "datasets": added}


def export_plot_image(model, plot_group: str, file_path: str, width: int = 1400, height: int = 900, font_size: int = 14) -> dict:
    """Write a plot group to a PNG file with a white background. The Image node is removed after it runs."""
    exports = model.java.result().export()
    tag = _numbered_tag(exports, "pimg")
    Path(file_path).parent.mkdir(parents=True, exist_ok=True)
    try:
        node = exports.create(tag, plot_group, "Image")
        try:
            # Without background = color, a server export gives a transparent PNG, which a dark viewer shows as black.
            _set_properties(node, {"imagetype": "png", "pngfilename": str(file_path), "size": "manualweb", "unit": "px",
                                   "width": str(width), "height": str(height), "fontsize": str(font_size),
                                   "background": "color", "options1d": "on", "options2d": "on", "options3d": "on",
                                   "logo1d": "off", "logo2d": "off", "logo3d": "off"})
            node.run()
        finally:
            exports.remove(tag)
    except Exception as e:
        return {"success": False, "error": f"Failed to export {plot_group}: {' '.join(str(e).split())[:400]}"}
    return {"success": True, "plot_group": plot_group, "file": str(file_path)}


PLANES = {"x": "yz", "y": "zx", "z": "xy"}


def plane_integral(model, axis: str, position: str, expressions: Sequence[str], dataset: Optional[str] = None) -> dict:
    """
    Integrate expressions over a cut plane normal to x, y, or z (3D models only).

    The plane can lie inside the domains, so it measures the flow through any
    cross-section, not only through a geometry face. Example: the flow in one
    channel is the integral of u * (y > y0) * (y < y1) on an x plane. The
    function removes its cut plane and its numerical node after it reads the values.
    """
    if axis not in PLANES:
        return {"success": False, "error": f"Unknown axis: {axis}. Use one of {sorted(PLANES)}."}
    exprs = [expressions] if isinstance(expressions, str) else list(expressions)
    if not exprs:
        return {"success": False, "error": "Give one or more expressions."}
    if _space_dimension(model) != 3:
        return {"success": False, "error": "plane_integral needs a 3D model."}
    res = model.java.result()
    ds_tag = _free_tag({str(t) for t in res.dataset().tags()}, "cpl_int")
    num_tag = _free_tag({str(t) for t in res.numerical().tags()}, "int_plane")
    try:
        cut = res.dataset().create(ds_tag, "CutPlane")
        try:
            if dataset:
                cut.set("data", dataset)
            cut.set("quickplane", PLANES[axis])
            cut.set(f"quick{axis}", str(position))
            node = res.numerical().create(num_tag, "IntSurface")
            try:
                node.set("data", ds_tag)
                node.set("expr", exprs)
                values = [float(row[0]) for row in node.getReal()]
            finally:
                res.numerical().remove(num_tag)
        finally:
            res.dataset().remove(ds_tag)
    except Exception as e:
        return {"success": False, "error": f"Failed to integrate on the {axis} plane at {position}: {str(e).strip().splitlines()[0]}"}
    return {"success": True, "axis": axis, "position": str(position), "expressions": exprs, "values": values}


def _free_tag(existing: set, base: str) -> str:
    i = 1
    while f"{base}{i}" in existing:
        i += 1
    return f"{base}{i}"


def _sweep_output(model, spec: dict, dataset: Optional[str]) -> float:
    """One sweep output. 'minus_entities' gives a difference, for example the pressure drop between two faces."""
    def stat(entities):
        r = evaluate_stat(model, spec.get("operation", "average"), spec["expression"], spec.get("entity_type", "boundary"),
                          entities, spec.get("unit"), dataset)
        if not r["success"]:
            raise ValueError(r["error"])
        return r["value"]
    value = stat(spec["entities"])
    if spec.get("minus_entities"):
        value -= stat(spec["minus_entities"])
    return value


def sweep_to_csv(
    model,
    study: str,
    parameter: str,
    values: Sequence,
    outputs: Sequence[dict],
    file_path: str,
    unit: Optional[str] = None,
    dataset: Optional[str] = None,
    stop_on_error: bool = False,
) -> dict:
    """
    For each parameter value: set the parameter, solve the study, evaluate the outputs, write one CSV row.

    Each output is a dict with "name", "expression", "entities", and optional "operation" (default
    "average"), "entity_type" (default "boundary"), "unit", and "minus_entities". With "minus_entities",
    the value is the statistic on "entities" minus the statistic on "minus_entities".

    The function writes the CSV again after each row, so the rows already done stay on disk if a later
    solve fails. Each solve starts from the initial values of the study, not from the solve before.
    """
    import csv
    import time

    from .study import study_label

    names = [o.get("name") for o in outputs]
    if not names or any(not n for n in names) or len(set(names)) != len(names):
        return {"success": False, "error": "Each output needs a unique 'name'."}
    if any("expression" not in o or "entities" not in o for o in outputs):
        return {"success": False, "error": "Each output needs 'expression' and 'entities'."}
    if not values:
        return {"success": False, "error": "Give one or more parameter values."}
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [parameter, *names, "solve_s", "status", "error"]
    label = study_label(model, study)
    rows = []
    for v in values:
        row = {parameter: v, "status": "ok", "error": ""}
        start = time.time()
        try:
            model.parameter(parameter, f"{v}[{unit}]" if unit else str(v))
            model.solve(label)
            row["solve_s"] = round(time.time() - start, 2)
            for o in outputs:
                row[o["name"]] = _sweep_output(model, o, dataset)
        except Exception as e:
            row.setdefault("solve_s", round(time.time() - start, 2))
            row["status"] = "failed"
            row["error"] = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        rows.append(row)
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        if row["status"] == "failed" and stop_on_error:
            break
    failed = [r[parameter] for r in rows if r["status"] == "failed"]
    return {"success": not failed, "file_path": str(path), "rows": rows, "failed_values": failed,
            "not_run": list(values)[len(rows):]}


def register_results_tools(mcp: FastMCP) -> None:
    """Register results tools with the MCP server."""
    
    @mcp.tool()
    def results_evaluate(
        expression: Union[str, Sequence[str]],
        unit: Optional[str] = None,
        dataset: Optional[str] = None,
        inner: Optional[Union[int, str, Sequence[int]]] = None,
        outer: Optional[Union[int, Sequence[int]]] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Evaluate an expression on a solution dataset.
        
        Args:
            expression: Expression(s) to evaluate, e.g., "es.normE" or ["x", "y", "es.normE"]
            unit: Desired unit for result, e.g., "V/m", "pF"
            dataset: Dataset name (default: uses default dataset)
            inner: For time-dependent solutions: index, 'first', 'last', or list of indices
            outer: For parametric sweeps: index or list of indices
            model_name: Model name (default: current model)
        
        Returns:
            Evaluated values as lists, or error message
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            result = model.evaluate(
                expression,
                unit=unit,
                dataset=dataset,
                inner=inner,
                outer=outer,
            )
            
            import numpy as np
            if isinstance(result, np.ndarray):
                if result.ndim == 0:
                    value = float(result)
                else:
                    value = result.tolist()
            elif isinstance(result, (list, tuple)):
                value = [v.tolist() if hasattr(v, 'tolist') else v for v in result]
            else:
                value = result
            
            return {
                "success": True,
                "expression": expression,
                "unit": unit,
                "dataset": dataset,
                "value": value,
                "shape": getattr(result, 'shape', None),
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to evaluate: {str(e)}"}
    
    @mcp.tool()
    def results_stat(
        operation: str,
        expression: str,
        entity_type: str,
        entities: Sequence[int],
        unit: Optional[str] = None,
        dataset: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Evaluate a max, min, average, or integral over chosen domains or boundaries of a 2D or 3D model.

        Example: the maximum temperature in domain 1 is
        results_stat("max", "T", "domain", [1], unit="degC").
        Get the numbers from geometry_get_domains and geometry_get_boundaries.

        Args:
            operation: "max", "min", "average", or "integral"
            expression: COMSOL expression, e.g. "T" or "ht.ntflux"
            entity_type: "domain" or "boundary"
            entities: Domain or boundary numbers
            unit: Result unit, e.g. "degC" (default: model unit)
            dataset: Dataset tag (default: first dataset of the model)
            model_name: Model name (default: current model)

        Returns:
            The value and the entities COMSOL applied, or an error
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return evaluate_stat(model, operation, expression, entity_type, entities, unit, dataset)

    @mcp.tool()
    def results_global_evaluate(
        expression: str,
        unit: Optional[str] = None,
        dataset: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Evaluate a global expression (returns a single scalar value).
        
        Common global expressions include:
        - Integration: "intop1(T)" where intop1 is an integration operator
        - Maximum: "maxop1(T)" 
        - Derived values: "2*es.intWe/U^2" for capacitance
        
        Args:
            expression: Global expression to evaluate
            unit: Desired unit for result
            dataset: Dataset name
            model_name: Model name (default: current model)
        
        Returns:
            The first value in "value", and all values in "values" when the
            dataset has several time steps or parameter values
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            result = model.evaluate(expression, unit=unit, dataset=dataset)
            
            import numpy as np
            values = np.asarray(result, dtype=float).flatten()
            answer = {
                "success": True,
                "expression": expression,
                "unit": unit,
                "value": float(values[0]),
            }
            if values.size > 1:
                answer["values"] = values.tolist()
            return answer
        except Exception as e:
            return {"success": False, "error": f"Failed to evaluate global expression: {str(e)}"}
    
    @mcp.tool()
    def results_inner_values(
        dataset: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Get inner solution indices and values (time steps in time-dependent study).
        
        Args:
            dataset: Dataset name (default: default dataset)
            model_name: Model name (default: current model)
        
        Returns:
            Arrays of indices and corresponding values (e.g., time values)
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            indices, values = model.inner(dataset)
            
            return {
                "success": True,
                "dataset": dataset,
                "indices": indices.tolist() if hasattr(indices, 'tolist') else list(indices),
                "values": values.tolist() if hasattr(values, 'tolist') else list(values),
                "count": len(values),
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to get inner values: {str(e)}"}
    
    @mcp.tool()
    def results_outer_values(
        dataset: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Get outer solution indices and values (parameter values in parametric sweep).
        
        Args:
            dataset: Dataset name (default: default dataset)
            model_name: Model name (default: current model)
        
        Returns:
            Arrays of indices and corresponding parameter values
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            indices, values = model.outer(dataset)
            
            return {
                "success": True,
                "dataset": dataset,
                "indices": indices.tolist() if hasattr(indices, 'tolist') else list(indices),
                "values": values.tolist() if hasattr(values, 'tolist') else list(values),
                "count": len(values),
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to get outer values: {str(e)}"}
    
    @mcp.tool()
    def results_export_data(
        node_name: Optional[str] = None,
        file_path: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Export data from an export node.
        
        Args:
            node_name: Export node name (default: run all exports)
            file_path: Output file path (overrides node setting)
            model_name: Model name (default: current model)
        
        Returns:
            Export confirmation with file path
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            model.export(node_name, file_path)
            
            return {
                "success": True,
                "node": node_name,
                "file": file_path,
                "message": f"Export completed: {node_name or 'all exports'}",
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to export data: {str(e)}"}
    
    @mcp.tool()
    def results_export_image(
        node_name: Optional[str] = None,
        file_path: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Export a plot as an image.
        
        Args:
            node_name: Plot export node name
            file_path: Output image path (e.g., "results.png", "field.png")
            model_name: Model name (default: current model)
        
        Returns:
            Export confirmation with file path
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            model.export(node_name, file_path)
            
            return {
                "success": True,
                "node": node_name,
                "file": file_path,
                "message": f"Image exported to: {file_path}",
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to export image: {str(e)}"}
    
    @mcp.tool()
    def results_dataset_add(
        dataset_type: str,
        properties: Optional[dict] = None,
        label: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Add a results dataset that a plot can read.

        Example: a cut plane at z = 12 mm is results_dataset_add("CutPlane",
        {"data": "dset2", "quickplane": "xy", "quickz": "12[mm]"}).

        Args:
            dataset_type: COMSOL type, e.g. "CutPlane", "CutLine3D", "Mirror3D", "Array3D"
            properties: COMSOL property names and values
            label: Name shown in the model tree
            model_name: Model name (default: current model)

        Returns:
            The new dataset tag, or an error
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return add_dataset(model, dataset_type, properties, label)

    @mcp.tool()
    def results_plot_add(
        group_type: str,
        features: Sequence[dict],
        dataset: Optional[str] = None,
        label: Optional[str] = None,
        properties: Optional[dict] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Add a plot group with its plot features, and run it. The plot stays in the model.

        Each feature is a dict: type (e.g. "Surface", "Slice", "Streamline", "ArrowVolume",
        "LineGraph"), and optional properties, entities, geometry, dimension, and subfeatures.
        A subfeature has the same keys, e.g. a "Color" expression on a streamline, or a
        "Selection" with geometry and dimension to limit a surface plot to chosen faces.

        Args:
            group_type: "PlotGroup3D", "PlotGroup2D", or "PlotGroup1D"
            features: Plot features, in draw order
            dataset: Dataset tag for the group
            label: Name shown in the model tree
            properties: Plot group property names and values
            model_name: Model name (default: current model)

        Returns:
            The plot group tag and feature tags, or an error
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return add_plot(model, group_type, features, dataset, label, properties)

    @mcp.tool()
    def results_plots_clear(model_name: Optional[str] = None) -> dict:
        """
        Remove all plot groups, and the datasets added with results_dataset_add.

        Args:
            model_name: Model name (default: current model)

        Returns:
            The removed tags, or an error
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return clear_plots(model)

    @mcp.tool()
    def results_plot_image(
        plot_group: str,
        file_path: str,
        width: int = 1400,
        height: int = 900,
        font_size: int = 14,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Write a plot group to a PNG file with a white background and no logo.

        Start mphserver with -graphics for 3D plots.

        Args:
            plot_group: Plot group tag from results_plot_add
            file_path: Output PNG path
            width: Image width in pixels
            height: Image height in pixels
            font_size: Font size
            model_name: Model name (default: current model)

        Returns:
            The file path, or an error
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return export_plot_image(model, plot_group, file_path, width, height, font_size)

    @mcp.tool()
    def results_exports_list(model_name: Optional[str] = None) -> dict:
        """
        List all export nodes defined in a model.
        
        Args:
            model_name: Model name (default: current model)
        
        Returns:
            List of export node names
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            exports = model.exports()
            return {
                "success": True,
                "exports": exports,
                "count": len(exports),
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to list exports: {str(e)}"}
    
    @mcp.tool()
    def results_plots_list(model_name: Optional[str] = None) -> dict:
        """
        List all plot nodes defined in a model.
        
        Args:
            model_name: Model name (default: current model)
        
        Returns:
            List of plot node names
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {
                "success": False,
                "error": f"Model not found: {model_name or 'no current model'}"
            }
        
        try:
            plots = model.plots()
            return {
                "success": True,
                "plots": plots,
                "count": len(plots),
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to list plots: {str(e)}"}

    @mcp.tool()
    def results_plane_integral(
        axis: str,
        position: str,
        expressions: Union[str, Sequence[str]],
        dataset: Optional[str] = None,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Integrate expressions over a cut plane normal to x, y, or z in a 3D model.

        Use it for the flow through a cross-section inside the domains, for example
        the flow of one channel: axis "x", position "0.05[m]",
        expressions ["u*(y>0[m])*(y<1.5e-3[m])"]. For an average, also integrate the
        same mask and divide.

        Args:
            axis: "x", "y", or "z" (the plane normal)
            position: Plane position, with a unit, e.g. "50[mm]"
            expressions: One expression or a list
            dataset: Solution dataset (default: the default dataset)
            model_name: Model name (default: current model)

        Returns:
            One value per expression
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return plane_integral(model, axis, position, expressions, dataset)

    @mcp.tool()
    def results_sweep_to_csv(
        study: str,
        parameter: str,
        values: list,
        outputs: list[dict],
        file_path: str,
        unit: Optional[str] = None,
        dataset: Optional[str] = None,
        stop_on_error: bool = False,
        model_name: Optional[str] = None
    ) -> dict:
        """
        Solve a study once for each parameter value and write the outputs to one CSV file.

        Each output: {"name", "expression", "entities", "operation" ("max", "min",
        "average", or "integral", default "average"), "entity_type" ("domain" or
        "boundary", default "boundary"), "unit", "minus_entities"}. With
        "minus_entities" the output is a difference, for example the pressure drop:
        {"name": "dp", "expression": "p", "entities": [1], "minus_entities": [9], "unit": "Pa"}.

        Each solve starts from the study's initial values. The CSV is written again
        after each row, so finished rows stay if a later solve fails.

        Args:
            study: Study tag (e.g. "std1") or label
            parameter: Global parameter name
            values: Parameter values
            outputs: Output definitions (see above)
            file_path: CSV file path
            unit: Unit of the parameter values, e.g. "mm"
            dataset: Dataset for the outputs (default: the default dataset)
            stop_on_error: Stop at the first failed value (default: go on)
            model_name: Model name (default: current model)

        Returns:
            The rows, the failed values, and the values not run
        """
        model = session_manager.get_model(model_name)
        if model is None:
            return {"success": False, "error": f"Model not found: {model_name or 'no current model'}"}
        return sweep_to_csv(model, study, parameter, values, outputs, file_path, unit, dataset, stop_on_error)
