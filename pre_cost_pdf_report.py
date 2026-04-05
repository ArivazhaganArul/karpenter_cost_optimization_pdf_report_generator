import subprocess
import json
import re
import os
from collections import defaultdict
from tqdm import tqdm
from datetime import datetime
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.platypus.tables import TableStyle

# -------------------------------
# Script directory
# -------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# -------------------------------
# Instance Specs Loader
# -------------------------------
SPEC_FILE = os.path.join(SCRIPT_DIR, "instance_specs.json")

def load_instance_specs():
    if os.path.exists(SPEC_FILE):
        with open(SPEC_FILE) as f:
            print(f"✅ Loaded instance specs from {SPEC_FILE}")
            return json.load(f)

    print("⚠️ Using fallback instance specs")
    return {
        "c6a.large": {"cpu": 2, "mem": 4},
        "c6a.xlarge": {"cpu": 4, "mem": 8},
        "c6a.2xlarge": {"cpu": 8, "mem": 16},
        "c6a.4xlarge": {"cpu": 16, "mem": 32},
        "c6a.8xlarge": {"cpu": 32, "mem": 64},
        "m6a.xlarge": {"cpu": 4, "mem": 16},
        "m6a.2xlarge": {"cpu": 8, "mem": 32},
        "m6a.4xlarge": {"cpu": 16, "mem": 64},
        "m6a.8xlarge": {"cpu": 32, "mem": 128},
        "r6a.xlarge": {"cpu": 4, "mem": 32},
        "r6a.2xlarge": {"cpu": 8, "mem": 64},
        "r6a.4xlarge": {"cpu": 16, "mem": 128},
        "r6a.8xlarge": {"cpu": 32, "mem": 256}
    }

# -------------------------------
# Shell Helpers
# -------------------------------
def run_kubectl_command(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print("Error:", result.stderr)
        return None
    return result.stdout

def run_shell_command(cmd):
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if result.returncode != 0:
        return None
    return result.stdout

# -------------------------------
# Nodepool & Node Metadata
# -------------------------------
def get_nodepools():
    cmd = ["kubectl", "get", "nodepools", "-o", "json"]
    output = run_kubectl_command(cmd)
    if not output:
        return []
    data = json.loads(output)
    nodepools = []
    for item in data.get("items", []):
        nodepools.append({
            "name": item["metadata"]["name"],
            "nodes": item.get("status", {}).get("resources", {}).get("nodes", 0)
        })
    return nodepools

def get_node_metadata():
    cmd = ["kubectl", "get", "nodes", "-o", "json"]
    output = run_kubectl_command(cmd)
    if not output:
        return {}, {}
    data = json.loads(output)
    instance_map = {}
    distribution = defaultdict(lambda: defaultdict(int))
    for item in data.get("items", []):
        metadata = item.get("metadata", {})
        labels = metadata.get("labels", {})
        node_name = metadata.get("name", "")
        if node_name.startswith("fargate-"):
            continue
        nodepool = labels.get("karpenter.sh/nodepool")
        instance_type = labels.get("node.kubernetes.io/instance-type")
        if not nodepool or not instance_type:
            continue
        distribution[nodepool][instance_type] += 1
        instance_map[node_name] = instance_type
    return instance_map, distribution

# -------------------------------
# Nodepool Utilization
# -------------------------------
def get_nodepool_utilization(nodepool):
    cmd = f"kube-capacity -u --node-labels karpenter.sh/nodepool={nodepool}"
    output = run_shell_command(cmd)
    if not output:
        return []
    lines = output.strip().split("\n")
    result = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 3:
            continue
        node = parts[0]
        if node == "*":
            continue
        cpu_raw = parts[2]
        mem_raw = parts[8] if len(parts) > 8 else parts[-1]
        cpu_match = re.search(r"\((\d+)%\)", cpu_raw)
        mem_match = re.search(r"\((\d+)%\)", mem_raw)
        cpu_pct = int(cpu_match.group(1)) if cpu_match else 0
        mem_pct = int(mem_match.group(1)) if mem_match else 0
        result.append({"node": node, "cpu": cpu_pct, "mem": mem_pct})
    return result

# -------------------------------
# Instance Helpers
# -------------------------------
def get_nodepool_instance_type(nodepool, distribution):
    instances = distribution.get(nodepool, {})
    if not instances:
        return None
    return max(instances, key=instances.get)

def adjust_instance_size(instance_type, direction):
    sizes = ["large", "xlarge", "2xlarge", "4xlarge", "8xlarge", "12xlarge", "24xlarge", "48xlarge"]
    try:
        family, size = instance_type.split(".")
        idx = sizes.index(size)
    except:
        return instance_type
    if direction == "down" and idx > 0:
        new_size = sizes[idx - 1]
    elif direction == "up" and idx < len(sizes) - 1:
        new_size = sizes[idx + 1]
    else:
        new_size = size
    return f"{family}.{new_size}"

# -------------------------------
# PDF filename helpers
# -------------------------------
def get_eks_cluster_name():
    output = run_shell_command("kubectl config current-context")
    if output:
        return output.strip().split("/")[-1]
    return "eks-cluster"

def generate_filename(cluster_name):
    folder = os.path.join(SCRIPT_DIR, "reports")
    os.makedirs(folder, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return os.path.join(folder, f"{cluster_name}_Karpenter_Cost_Optimization_{ts}.pdf")

# -------------------------------
# PDF Generation
# -------------------------------
def generate_pdf(nodepools, instance_map, distribution, instance_specs, filename=None):
    if filename is None:
        filename = "karpenter_cost_optimization_report.pdf"
    doc = SimpleDocTemplate(filename, pagesize=A4)
    elements = []
    styles = getSampleStyleSheet()
    heading_center_style = ParagraphStyle(
        'Heading2Center',
        parent=styles['Heading2'],
        alignment=1,
        fontName='Helvetica-Bold',
        fontSize=12,
        textColor=colors.darkblue,
        spaceAfter=10,
        spaceBefore=20
    )
    elements.append(Paragraph("Karpenter Cost Optimization Report", styles['Title']))

    # --- 1. Nodepool Count ---
    elements.append(Paragraph("Nodepool with node count", heading_center_style))
    pdf_data = [["NODEPOOL", "NODES"]]
    for np in tqdm(nodepools, desc="Nodepool Count"):
        pdf_data.append([np["name"], np["nodes"]])
    t = Table(pdf_data, colWidths=[250, 50])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.grey),
        ('TEXTCOLOR',(0,0),(-1,0),colors.whitesmoke),
        ('ALIGN',(1,1),(-1,-1),'RIGHT'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.black)
    ]))
    elements.append(t)
    elements.append(Spacer(1,12))

    # --- 2. Instance Distribution ---
    elements.append(Paragraph("Instance Distribution", heading_center_style))
    pdf_data = [["NODEPOOL", "INSTANCE-TYPE", "COUNT"]]
    for nodepool in tqdm(distribution, desc="Instance Distribution"):
        for instance, count in distribution[nodepool].items():
            pdf_data.append([nodepool, instance, count])
    t = Table(pdf_data, colWidths=[200, 150, 50])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.grey),
        ('TEXTCOLOR',(0,0),(-1,0),colors.whitesmoke),
        ('ALIGN',(2,1),(-1,-1),'RIGHT'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.black)
    ]))
    elements.append(t)
    elements.append(Spacer(1,12))

    # --- 3. Nodepool Summary ---
    elements.append(Paragraph("Nodepool Request Summary", heading_center_style))
    pdf_data = [["NODEPOOL", "HOSTNAME", "INSTANCE TYPE", "CPU%", "MEM%"]]
    for np in tqdm(nodepools, desc="Nodepool Summary"):
        nodes = get_nodepool_utilization(np["name"])
        first = True
        for n in nodes:
            node_name = n["node"]
            instance = instance_map.get(node_name, "unknown")
            if first:
                pdf_data.append([np["name"], node_name, instance, n["cpu"], n["mem"]])
                first = False
            else:
                pdf_data.append(["", node_name, instance, n["cpu"], n["mem"]])
    t = Table(pdf_data, colWidths=[170, 220, 120, 40, 40])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.grey),
        ('TEXTCOLOR',(0,0),(-1,0),colors.whitesmoke),
        ('ALIGN',(3,1),(-1,-1),'RIGHT'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.black)
    ]))
    elements.append(t)
    elements.append(Spacer(1,12))

    # --- 4. Cost Optimization Recommendations ---
    elements.append(Paragraph("Cost Optimization Recommendations", heading_center_style))
    pdf_data = [["NODEPOOL", "CPU%", "MEM%", "INSTANCE", "RECOMMENDATION"]]

    # Paragraph style for wrapping recommendation text
    wrap_style = ParagraphStyle(
        name='wrap',
        fontName='Helvetica',
        fontSize=10,
        leading=12,
        wordWrap='LTR'   # enables text wrapping
    )

    for np in tqdm(nodepools, desc="Cost Optimization"):
        name = np["name"]
        nodes = get_nodepool_utilization(name)
        current_instance = get_nodepool_instance_type(name, distribution)

        if not nodes or not current_instance:
            pdf_data.append([name, 0, 0, "-", "No workload"])
            continue

        # --- Basic stats ---
        cpu_vals = [n["cpu"] for n in nodes]
        mem_vals = [n["mem"] for n in nodes]
        min_cpu = min(cpu_vals)
        max_cpu = max(cpu_vals)
        min_mem = min(mem_vals)
        max_mem = max(mem_vals)
        cpu_range = max_cpu - min_cpu
        mem_range = max_mem - min_mem

        # --- Weighted utilization for mixed instance types ---
        total_cpu_used = sum((n["cpu"]/100) * instance_specs[instance_map[n["node"]]]["cpu"] for n in nodes)
        total_mem_used = sum((n["mem"]/100) * instance_specs[instance_map[n["node"]]]["mem"] for n in nodes)
        total_cpu_capacity = sum(instance_specs[instance_map[n["node"]]]["cpu"] for n in nodes)
        total_mem_capacity = sum(instance_specs[instance_map[n["node"]]]["mem"] for n in nodes)

        weighted_cpu_util = total_cpu_used / total_cpu_capacity * 100
        weighted_mem_util = total_mem_used / total_mem_capacity * 100

        # --- Extract current instance family ---
        current_family = current_instance.split(".")[0]

        recommendation_list = []

        # --- Recommendation engine (multiple recommendations allowed) ---
        if weighted_cpu_util < 48 and weighted_mem_util < 48:
            new_instance = adjust_instance_size(current_instance, "down")
            recommendation_list.append(f"Underutilized → scale down to {new_instance}")
        if weighted_cpu_util > 90 and weighted_mem_util > 90:
            new_instance = adjust_instance_size(current_instance, "up")
            recommendation_list.append(f"Overutilized → scale up to {new_instance}")
        if weighted_mem_util > 65 and weighted_cpu_util < 48:
            recommended_families = ["r6a", "r5a", "m6a", "m5a"]
            if current_family in recommended_families:
                recommendation_list.append(f"Memory-intensive → already using {current_family}, recheck workload")
            else:
                recommendation_list.append(f"Memory-intensive → consider {', '.join(recommended_families)}")
        if weighted_cpu_util > 65 and weighted_mem_util < 48:
            recommended_families = ["c6a", "c5a"]
            if current_family in recommended_families:
                recommendation_list.append(f"CPU-intensive → already using {current_family}, recheck workload")
            else:
                recommendation_list.append(f"CPU-intensive → consider {', '.join(recommended_families)}")
        if cpu_range > 40:
            recommendation_list.append("High CPU variance → rebalance workloads")
        if mem_range > 40:
            recommendation_list.append("High memory variance → rebalance workloads")
        if max_cpu > 80 and min_cpu < 30:
            recommendation_list.append("Skewed CPU usage → consider resizing")
        if max_mem > 80 and min_mem < 30:
            recommendation_list.append("Skewed memory usage → consider resizing")
        if 45 <= weighted_cpu_util <= 65 and 45 <= weighted_mem_util <= 65:
            recommendation_list.append("Moderate utilization → monitor")

        # Join multiple recommendations with line breaks for wrapping
        recommendation_text = " | ".join(recommendation_list) if recommendation_list else "Moderate/mixed usage → Required manual check"

        pdf_data.append([name, round(weighted_cpu_util, 1), round(weighted_mem_util, 1), current_instance, Paragraph(recommendation_text, wrap_style)])

    # --- Create table with wrapped recommendation column ---
    col_widths = [170, 40, 40, 80, 220]
    t = Table(pdf_data, colWidths=col_widths)
    t.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.grey),
        ('TEXTCOLOR',(0,0),(-1,0),colors.whitesmoke),
        ('ALIGN', (0,0), (-1,0), 'CENTER'),
        ('ALIGN',(1,1),(-2,-1),'RIGHT'),
        ('VALIGN',(0,0),(-1,-1),'TOP'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.black)
    ]))
    elements.append(t)

    doc.build(elements)
    print(f"\n✅ PDF report generated: {filename}")

# -------------------------------
# MAIN
# -------------------------------
if __name__ == "__main__":
    instance_specs = load_instance_specs()
    nodepools = get_nodepools()
    instance_map, distribution = get_node_metadata()
    cluster_name = get_eks_cluster_name()
    pdf_file = generate_filename(cluster_name)
    generate_pdf(nodepools, instance_map, distribution, instance_specs, filename=pdf_file)