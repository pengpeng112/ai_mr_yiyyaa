function main(inputs) {
  const mrType = String((inputs && inputs.mr_type) || "").trim();
  return {
    result: JSON.stringify({
      error: "unsupported_mr_type",
      mr_type: mrType
    })
  };
}
